"""话术文档导入：把本地文档（txt/md/csv/tsv/json/docx/xlsx）解析成话术条目。

设计要点：
- 纯文本类（txt/md）：一行一条，空行分段；自动去掉列表序号、markdown 标记。
- 表格类（csv/tsv/xlsx）：识别表头（text/内容/话术），可带 role/trigger/keywords/priority 列；
  没有表头就把第一列当话术。
- docx：读段落；表格里的行也一并读。
- json：数组，元素可为字符串或对象（键名兼容 text/content/话术）。
- 所有文本统一做长度校验（1–300 字），过长的按句号切分。

行级语义过滤（2026-12-03 新增）：
原来唯一的准入判据是「长度 ≥ 2」，于是页眉页脚、章节标题、「点击这里进入后台」这类操作指引、
免责声明、书面叙述段落全部被当成话术入库。入库之后它们不会被播（占着主循环游标）、
匹配不到任何关键词，还让「弹幕问题在话术库里找得到吗」的判断失真。
现在每一行都过一遍 `classify.classify_line`，被排除的行连同原因一起记进 `excluded`，
前端预览可以逐条看到「为什么这条不算话术」，而不是只看到一个 parsed 数字。
表格里用户显式指定了「内容」列时按 `explicit=True` 放宽：那是用户圈定的列，只挡明显垃圾。
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field

from .classify import (DOC, KEEP, META, NOTE, PROSE, classify_line,
                      item_heading_title, section_head_reason, side_note_reason, Verdict)
from . import layout
from .layout import (ADVISORY, APPENDIX, BODY, FRONT, TBL_COLUMN, TBL_DATA, TBL_QA,
                     TBL_SCRIPTS)

MAX_TEXT_LEN = 300
MIN_TEXT_LEN = 2

ROLE_ALIASES = {
    "主播": "anchor", "主": "anchor", "anchor": "anchor", "main": "anchor",
    "助播": "assistant", "副播": "assistant", "assistant": "assistant", "sub": "assistant",
}

TRIGGER_ALIASES = {
    "主循环": "always", "循环": "always", "always": "always", "loop": "always",
    "开场白": "opening", "开场": "opening", "opening": "opening", "开场话术": "opening", "opening_line": "opening",
    "关键词": "keyword", "keyword": "keyword", "kw": "keyword",
    "进场": "welcome", "欢迎": "welcome", "welcome": "welcome",
    "关注": "follow", "follow": "follow",
    "礼物": "gift", "gift": "gift",
    "点赞": "like", "like": "like",
    "报时": "report_time", "报时time": "report_time", "report_time": "report_time",
    # 互动口令：主播喊「扣 1」后观众对号入座的回应。关键词列写口令值（1/2/扣3 都认）。
    "口令": "order", "互动口令": "order", "扣1": "order", "对号": "order",
    "order": "order", "order_line": "order",
}

# 表头别名 → 字段名
HEADER_ALIASES = {
    "text": "text", "内容": "text", "话术": "text", "文案": "text", "台词": "text", "content": "text", "sentence": "text",
    "role": "role", "角色": "role", "身份": "role",
    "trigger": "trigger", "触发": "trigger", "类型": "trigger", "场景": "trigger",
    "keywords": "keywords", "keyword": "keywords", "关键词": "keywords",
    "priority": "priority", "优先级": "priority", "权重": "priority",
}

# 列表前缀：1. / 1、/ - / * / • / （1） / 一、  （中文常不带空格）
_LIST_PREFIX = re.compile(
    r"^\s*(?:[-*•·]\s+"
    r"|[(（]?\d{1,3}[)）.、]\s*"
    r"|[一二三四五六七八九十]{1,3}[、.]\s*)"
)
_MD_HEADING = re.compile(r"^\s*#{1,6}\s+")
_MD_BOLD = re.compile(r"\*\*(.+?)\*\*")
_SENTENCE_SPLIT = re.compile(r"(?<=[。！？!?；;])")


@dataclass
class Excluded:
    """被排除的一行：原文 + 判定原因，用于前端展示「为什么没进来」。"""

    text: str
    reason: str
    verdict: str = ""


@dataclass
class ParsedItem:
    text: str
    role: str = "anchor"
    trigger: str = "always"
    keywords: list[str] = field(default_factory=list)
    priority: int = 0


@dataclass
class ParseResult:
    items: list[ParsedItem] = field(default_factory=list)
    total_lines: int = 0
    dropped: int = 0
    fmt: str = ""
    warnings: list[str] = field(default_factory=list)
    excluded: list[Excluded] = field(default_factory=list)
    # 各行判定计数，前端用来显示「保留 N / 排除 M（元信息 a、说明 b、正文 c）」
    stats: dict[str, int] = field(default_factory=dict)
    # 版式判定结果（文档类型 + 各区段条数），前端导入前就能确认识别对不对
    layout: dict = field(default_factory=dict)


# ---------------------------------------------------------------- 文本清洗

def clean_line(raw: str) -> str:
    """去掉列表序号、markdown 标记、多余空白。"""
    s = raw.strip()
    if not s:
        return ""
    s = _MD_HEADING.sub("", s)
    s = _LIST_PREFIX.sub("", s)
    s = _MD_BOLD.sub(r"\1", s)
    s = s.replace("`", "").strip()
    return s


def split_long(text: str) -> list[str]:
    """超过 MAX_TEXT_LEN 的长句按句号切分；仍超长的硬切。"""
    if len(text) <= MAX_TEXT_LEN:
        return [text]
    parts, buf = [], ""
    for seg in _SENTENCE_SPLIT.split(text):
        if not seg:
            continue
        if len(buf) + len(seg) <= MAX_TEXT_LEN:
            buf += seg
        else:
            if buf:
                parts.append(buf)
            while len(seg) > MAX_TEXT_LEN:
                parts.append(seg[:MAX_TEXT_LEN])
                seg = seg[MAX_TEXT_LEN:]
            buf = seg
    if buf:
        parts.append(buf)
    return [p.strip() for p in parts if len(p.strip()) >= MIN_TEXT_LEN]


def to_lines(text: str) -> list[str]:
    """把整段文本切成话术候选行。markdown 标题视为分节标题，不当作话术。"""
    out: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if _MD_HEADING.match(raw):
            continue
        s = clean_line(raw)
        if len(s) < MIN_TEXT_LEN:
            continue
        out.extend(split_long(s))
    return out


# ---------------------------------------------------------------- 行级准入

def _tally(res: ParseResult, verdict: str, text: str, reason: str) -> None:
    """记录一条被排除的行。"""
    res.stats[verdict] = res.stats.get(verdict, 0) + 1
    if len(res.excluded) < 300:   # 只留样例，避免整篇说明书把预览接口撑爆
        res.excluded.append(Excluded(text=text[:120], reason=reason, verdict=verdict))


def admit_line(res: ParseResult, raw: str, *, role: str = "anchor", trigger: str = "always",
               keywords: list[str] | None = None, priority: int = 0, explicit: bool = False,
               style: str = "") -> None:
    """判定一行并决定是否入库。

    `explicit=True` 表示这行来自用户显式指定的「内容」列：此时只挡元信息与符号行，
    不按语气排除——用户圈了这一列就是信任这一列。

    `style` 是 docx 段落的样式名。Word 里标成「标题 1」「副标题」「题注」的段落是
    文档骨架（目录、索引、章节名），无论语义像不像话术都不能入库。
    """
    # 章节标题要在剥列表序号之前判：clean_line 会吃掉行首的「一、」，
    # 剩下的半截标题再也没有任何特征可以识别。
    sec = section_head_reason(raw)
    if sec:
        _tally(res, META, clean_line(raw), sec)
        return
    cleaned = clean_line(raw)
    if len(cleaned) < MIN_TEXT_LEN:
        res.stats["empty"] = res.stats.get("empty", 0) + 1
        return
    v = classify_line(cleaned, style=style)
    if explicit:
        # 显式列：只排除格式垃圾与过短；语气判断交回用户
        if v.verdict in (META, "empty") and v.reason not in ("过短(2字)",):
            _tally(res, v.verdict, cleaned, v.reason)
            return
        use_text = cleaned
    else:
        if not v.keep:
            _tally(res, v.verdict, cleaned, v.reason)
            return
        use_text = v.text or cleaned
    use_role = v.role or role
    use_trigger = trigger
    kws = list(keywords or [])
    if v.trigger:
        # 行内写了「触发：关键词」，但没有关键词可配，退回主循环，避免入库即哑火
        norm = normalize_trigger(v.trigger)
        use_trigger = norm
        if norm == "keyword" and not kws:
            use_trigger = "always"
    elif use_trigger == "keyword" and not kws:
        use_trigger = "always"
    res.stats[KEEP if v.verdict in (KEEP, NOTE) else "kept_explicit"] = (
        res.stats.get(KEEP if v.verdict in (KEEP, NOTE) else "kept_explicit", 0) + 1
    )
    for piece in split_long(use_text):
        res.items.append(ParsedItem(text=piece, role=use_role, trigger=use_trigger,
                                    keywords=kws, priority=priority))


def normalize_role(v: str | None) -> str:
    return ROLE_ALIASES.get((v or "").strip().lower(), ROLE_ALIASES.get((v or "").strip(), "anchor"))


def normalize_trigger(v: str | None) -> str:
    k = (v or "").strip()
    return TRIGGER_ALIASES.get(k.lower(), TRIGGER_ALIASES.get(k, "always"))


def parse_keywords(v: str | None) -> list[str]:
    if not v:
        return []
    parts = re.split(r"[,，;；|/、\s]+", str(v))
    return [p.strip() for p in parts if p.strip()][:10]


def parse_priority(v, default: int = 0) -> int:
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return default
    return max(-999, min(999, n))


# ---------------------------------------------------------------- 各格式解析

def _decode(data: bytes) -> tuple[str, str]:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            return "", "utf-16(replace)"
    for enc in ("utf-8-sig", "gb18030", "big5"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace"), "utf-8(replace)"


def parse_plain(data: bytes, fmt: str) -> ParseResult:
    text, enc = _decode(data)
    res = ParseResult(fmt=fmt)
    if enc not in ("utf-8-sig", "utf-8"):
        res.warnings.append(f"文件按 {enc} 解码")
    lines = [x for x in text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if x.strip()]
    res.total_lines = len(lines)
    # 纯文本也先看版式：有「一、」「## 一、」这类章节标题的，说明区和「注意事项」区
    # 一样不该进库；没有标题信号的整篇算正文，保持原来的逐行判定不变。
    blocks = layout.blocks_from_lines(lines)
    prof = layout.profile_of(blocks)
    regions = layout.regions_of(blocks, prof)
    res.layout = _layout_brief(prof, regions, blocks)
    for b in blocks:
        raw = b.text
        region = layout.region_at(regions, b.index)
        if region in (ADVISORY, APPENDIX):
            _tally(res, DOC, clean_line(raw), "给主播自己看的章节，不是口播")
            continue
        if _MD_HEADING.match(raw):
            _tally(res, META, raw.strip(), "markdown 标题")
            continue
        if region == FRONT:
            _tally(res, DOC, clean_line(raw), "说明区/标题区")
            continue
        for piece in split_long(clean_line(raw)):
            if len(piece) >= MIN_TEXT_LEN:
                admit_line(res, piece)
    res.dropped = max(0, res.total_lines - len(res.items))
    _summarize(res)
    return res


def _unquote(text: str) -> str:
    """剥掉整行最外层的成对引号。作者用引号标记「这句要念」，念的时候不该带引号。"""
    t = text.strip()
    pairs = (('"', '"'), ("\u201c", "\u201d"), ("\u300c", "\u300d"), ("\u300e", "\u300f"))
    for a, b in pairs:
        if len(t) > 2 and t.startswith(a) and t.endswith(b):
            inner = t[len(a):-len(b)].strip()
            if inner:
                return inner
    return t


def _cell_heading(line: str) -> bool:
    """单元格里的小标题，不是要念的话。

    容器型表格的作者用引号标记「这一句要念」，加不了引号的（「先记住一句：…」）
    也会带句末标点。小标题两样都没有——「2 天 1 晚 —— 时间短、想换个地方歇一晚的」
    「先说房型，别记乱了——两类套餐、三种房型」。靠这条排版约定区分，比看语气可靠。
    """
    if layout.is_quoted(line):
        return False
    if re.search(r"[。！？!?；;]", line):
        return False
    return len(line) <= 32


def _admit_cell(res: ParseResult, cell_text: str) -> None:
    """准入一个表格单元格。

    容器型表格（正文整段写在单列长单元格里）靠换行分句，一行就是一句要念的话。
    逐行判而不是整格判：整格里既有口播句也有作者旁白，整格判必错。
    带成对引号的行直接算口播——那是作者的排版约定「这一句要念」，不再过语气判断；
    没有引号的行仍走 admit_line 的正常规则。
    """
    lines = [x.strip() for x in
             cell_text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if x.strip()]
    # 「不带标点的短行算小标题」只在这张表确实用引号标记口播时才生效：
    # 作者既然用了引号约定，没加引号的短行就是标题；不用引号的表格照常逐行判，不许误杀。
    n_quoted = sum(1 for x in lines if layout.is_quoted(x))
    strict_quotes = n_quoted >= 2 and n_quoted * 2 >= len(lines)
    for line in lines:
        if not line:
            continue
        tag = side_note_reason(line)
        if tag:
            _tally(res, DOC, clean_line(line), f"单元格内旁白「{tag}」")
            continue
        if strict_quotes and _cell_heading(line):
            _tally(res, META, clean_line(line), "单元格内小标题")
            continue
        if layout.is_quoted(line):
            for piece in split_long(clean_line(_unquote(line))):
                if len(piece) < MIN_TEXT_LEN:
                    continue
                res.stats[KEEP] = res.stats.get(KEEP, 0) + 1
                res.items.append(ParsedItem(text=piece))
            continue
        admit_line(res, line)


_LAYOUT_KIND = {FRONT: "标题/说明区", BODY: "正文区",
                APPENDIX: "附录", ADVISORY: "主播自用章节"}
_TABLE_KIND = {TBL_SCRIPTS: "话术容器表", TBL_DATA: "数据表",
               TBL_QA: "问答表", TBL_COLUMN: "列式表"}


def _layout_brief(prof, regions, blocks: list) -> dict:
    """给前端看的版式摘要：这份文档被当成什么、每一区段有几块。

    导入前用户就能看出「识别对不对」——正文区 0 条、主播自用 80 条，一眼就知道错了。
    """
    if prof.body_in_tables:
        kind = "表格容器型（正文写在表格单元格里）"
    elif prof.anchored:
        kind = "条目分条型（按「第N条」分条）"
    elif prof.skeleton_blocks or prof.head_blocks:
        kind = "章节型（按标题分层）"
    else:
        kind = "普通文档（无骨架，整篇按正文）"
    counts = {FRONT: 0, BODY: 0, APPENDIX: 0, ADVISORY: 0}
    for b in blocks:
        if b.kind != "p":
            continue
        r = layout.region_at(regions, b.index)
        counts[r] = counts.get(r, 0) + 1
    tables = {}
    for ti in range(len(prof.table_roles)):
        role = prof.table_roles.get(ti, TBL_DATA)
        tables[_TABLE_KIND.get(role, role)] = tables.get(_TABLE_KIND.get(role, role), 0) + 1
    return {
        "kind": kind,
        "anchored": bool(prof.anchored),
        "body_in_tables": bool(prof.body_in_tables),
        # 区段名直接做键：前端拿 count 时不用再和一个数组下标对齐，
        # 也就不会出现「加了新区段、两个数组错位」这种静默错。
        "region_counts": {_LAYOUT_KIND.get(r, r): counts[r] for r in counts},
        "tables": [{"kind": k, "count": v} for k, v in tables.items()],
    }


def _summarize(res: ParseResult) -> None:
    """把排除原因汇成给人看的一句话，放在 warnings 尾部。"""
    kept = res.stats.get(KEEP, 0)
    meta = res.stats.get(META, 0)
    doc = res.stats.get(DOC, 0)
    prose = res.stats.get(PROSE, 0)
    if not (meta or doc or prose):
        return
    parts = []
    if meta:
        parts.append(f"元信息 {meta}")
    if doc:
        parts.append(f"说明/操作指引 {doc}")
    if prose:
        parts.append(f"书面正文 {prose}")
    res.warnings.append(f"已排除 {sum([meta, doc, prose])} 行非话术内容（{'、'.join(parts)}），保留 {kept} 行")


def parse_table_rows(rows: list[list[str]], fmt: str) -> ParseResult:
    """表格类：首行若含已知表头则按列取，否则第一列当话术。"""
    res = ParseResult(fmt=fmt)
    rows = [[(c or "").strip() for c in r] for r in rows]
    rows = [r for r in rows if any(r)]
    if not rows:
        return res
    res.total_lines = len(rows)

    header = [HEADER_ALIASES.get(c.lower(), HEADER_ALIASES.get(c, "")) for c in rows[0]]
    has_header = "text" in header
    if has_header:
        idx = {name: i for i, name in enumerate(header) if name}
        body = rows[1:]
    else:
        idx = {"text": 0}
        body = rows

    for r in body:
        def cell(name: str) -> str:
            i = idx.get(name)
            if i is None or i >= len(r):
                return ""
            return r[i]

        raw_text = cell("text")
        if not raw_text:
            continue
        trigger = normalize_trigger(cell("trigger")) if "trigger" in idx else "always"
        kws = parse_keywords(cell("keywords")) if "keywords" in idx else []
        role = normalize_role(cell("role")) if "role" in idx else "anchor"
        prio = parse_priority(cell("priority"), 0) if "priority" in idx else 0
        for piece in split_long(clean_line(raw_text)):
            # 有表头时这一列是用户显式圈定的「内容」，只挡格式垃圾
            admit_line(res, piece, role=role, trigger=trigger, keywords=kws,
                       priority=prio, explicit=has_header)
    res.dropped = max(0, res.total_lines - len(res.items))
    _summarize(res)
    return res


def parse_csv(data: bytes, fmt: str) -> ParseResult:
    text, enc = _decode(data)
    sample = text[:4096]
    delim = "\t" if fmt == "tsv" else ","
    if fmt == "csv":
        try:
            delim = csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
        except csv.Error:
            delim = ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    res = parse_table_rows(rows, fmt)
    if enc not in ("utf-8-sig", "utf-8"):
        res.warnings.append(f"文件按 {enc} 解码")
    return res


def parse_json(data: bytes) -> ParseResult:
    text, _ = _decode(data)
    res = ParseResult(fmt="json")
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as e:
        res.warnings.append(f"JSON 解析失败：{e}")
        return res
    if isinstance(obj, dict):
        obj = obj.get("scripts") or obj.get("items") or obj.get("data") or []
    if not isinstance(obj, list):
        res.warnings.append("JSON 顶层不是数组，也没有 scripts/items/data 字段")
        return res
    res.total_lines = len(obj)
    for el in obj:
        if isinstance(el, str):
            # JSON 是结构化数据，数组元素即用户圈定的内容，只挡格式垃圾
            admit_line(res, clean_line(el), explicit=True)
        elif isinstance(el, dict):
            raw = el.get("text") or el.get("content") or el.get("话术") or el.get("内容") or ""
            if not raw:
                continue
            trigger = normalize_trigger(el.get("trigger") or el.get("触发"))
            kws = parse_keywords(",".join(el.get("keywords") or [])) if isinstance(el.get("keywords"), list) else parse_keywords(el.get("keywords"))
            admit_line(res, clean_line(str(raw)),
                       role=normalize_role(el.get("role") or el.get("角色")),
                       trigger=trigger, keywords=kws,
                       priority=parse_priority(el.get("priority") or el.get("优先级"), 0),
                       explicit=True)
    res.dropped = max(0, res.total_lines - len(res.items))
    _summarize(res)
    return res


def parse_docx(data: bytes) -> ParseResult:
    """解析 .docx：先探版式，再按区段与表格角色切。

    为什么不是「逐行判」：真实口播稿是有结构的——标题 → 使用说明 → 正文区
    （可能按「第N条」分条）→ 附录速查表。同一句话落在「正文区」和「注意事项」里
    应当得到不同结论，而单行分类器看不到位置。所以这里先用 layout 探出版式
    （有没有条目锚点、表格是话术容器还是数据表），切出区段，再在区段内逐行判定。

    四种真实形态都走这一条路：
    ① 锚点分条型：段落实体，「第N条｜标题」+ 若干口播段；
    ② 表格容器型：正文整段写在单列长单元格里，单元格内换行即一句；
    ③ 问答表型：两列表「家人问 | 你答」，只取答列；
    ④ 普通文档：无骨架无锚点，整篇按正文处理（老行为不许变）。
    """
    try:
        import docx  # type: ignore
    except ImportError:
        return ParseResult(fmt="docx", warnings=["服务端缺少 python-docx，无法解析 .docx，请先安装"])
    res = ParseResult(fmt="docx")
    try:
        doc = docx.Document(io.BytesIO(data))
    except Exception as e:  # noqa: BLE001
        res.warnings.append(f"docx 打开失败：{e}")
        return res

    blocks = layout.blocks_from_docx(doc)
    if not blocks:
        return res
    prof = layout.profile_of(blocks)
    regions = layout.regions_of(blocks, prof)
    if prof.anchored:
        res.warnings.append("按「第N条」条目锚点分组：同一条文案的多个自然段合并为一条话术")
    res.layout = _layout_brief(prof, regions, blocks)

    n_para = 0
    pending: list[str] | None = None   # 当前条目的正文片段；None = 不在任何条目内

    def _flush() -> None:
        """把攒下的正文并成一条话术入库。"""
        nonlocal pending
        if not pending:
            pending = None
            return
        merged = "".join(pending).strip()
        pending = None
        if not merged:
            return
        res.stats[KEEP] = res.stats.get(KEEP, 0) + 1
        for piece in split_long(merged):
            res.items.append(ParsedItem(text=piece))

    for b in blocks:
        region = layout.region_at(regions, b.index)
        if b.kind == "cell":
            continue                      # 表格统一在下面按整张表的角色处理
        n_para += 1
        raw = b.text
        cleaned = clean_line(raw)

        # ① 只给主播自己看的章节：整段排除。这类章节的口语程度和正文一致
        #    （「不做假背书：没真买别说"我自己囤了两张"」），单行判不出来。
        if region in (ADVISORY, APPENDIX):
            _flush()
            _tally(res, DOC, cleaned, "给主播自己看的章节，不是口播")
            continue

        title = layout.item_heading_text(raw)
        if title:
            _flush()
            _tally(res, META, cleaned, "条目编号行")
            pending = []
            continue

        sec = section_head_reason(raw)
        if sec:
            _flush()
            _tally(res, META, cleaned, sec)
            continue

        if b.index == 0 and len(raw.strip()) <= 32 and not re.search(r"[。！？!?；;]", raw):
            _flush()
            _tally(res, META, cleaned, "文档大标题")
            continue

        if len(cleaned) < MIN_TEXT_LEN:
            continue

        if region == FRONT:
            _flush()
            _tally(res, DOC, cleaned, "说明区/标题区，不是口播正文")
            continue

        # ② 行内旁白：「〔说给你听：…〕」是作者写给执行人的注解
        tag_cn = side_note_reason(raw)
        if tag_cn:
            _flush()
            _tally(res, DOC, cleaned, f"行内旁白「{tag_cn}」")
            continue

        v = classify_line(cleaned, style=b.style)
        _rescueable = v.verdict == PROSE or (v.verdict == DOC and v.reason.startswith("操作/规章"))
        if not v.keep and pending is not None and _rescueable:
            # 已经排在某条文案下面，就是这条的正文：分类器看不到上下文，这里能。
            v = Verdict(KEEP, "", text=cleaned)
        if v.keep:
            body = v.text or cleaned
            if pending is None:
                res.stats[KEEP] = res.stats.get(KEEP, 0) + 1
                for piece in split_long(body):
                    res.items.append(ParsedItem(text=piece, role=v.role or "anchor"))
            else:
                pending.append(body)
        else:
            _tally(res, v.verdict, cleaned, v.reason)

    _flush()

    # ③ 表格按整张表的角色分派，而不是一律取第 0 列：
    #    scripts（单列长单元格）→ 单元格内换行拆句，逐句判；
    #    qa（「家人问 | 你答」）→ 只取答列；
    #    data（商品表、索引表、节奏表）→ 整张跳过，留一条记录说明跳过了什么。
    n_table = 0
    for ti, table in enumerate(doc.tables):
        role = prof.table_roles.get(ti, TBL_DATA)
        try:
            rows = [[(c.text or "") for c in r.cells] for r in table.rows]
        except Exception:  # noqa: BLE001  损坏的表格跳过，不影响其他内容
            continue
        if not rows:
            continue
        if role == TBL_DATA:
            _tally(res, META, f"表格 {ti + 1}：{' / '.join(c.strip()[:10] for c in rows[0][:4])}",
                   f"{len(rows)} 行 {len(rows[0])} 列的数据表，不是话术容器")
            continue
        if role == TBL_QA:
            col = prof.answer_cols.get(ti, len(rows[0]) - 1)
            for r in rows[1:]:
                if col < len(r) and r[col].strip():
                    n_table += 1
                    _admit_cell(res, r[col])
            continue
        # scripts / column：第 0 列（或显式「内容」列）
        header = [HEADER_ALIASES.get((c or "").strip().lower(),
                                     HEADER_ALIASES.get((c or "").strip(), "")) for c in rows[0]]
        if "text" in header:
            col = header.index("text")
            body_rows = rows[1:]
        else:
            col = 0
            body_rows = rows
        for r in body_rows:
            if col < len(r) and r[col].strip():
                n_table += 1
                _admit_cell(res, r[col])

    # 总数按实际判定过的行数算（含单元格内拆出的行），否则「总行数」比「保留+排除」小，
    # 用户看到的两个数字对不上。
    res.total_lines = sum(res.stats.values())
    res.dropped = max(0, res.total_lines - len(res.items))
    _summarize(res)
    return res


def parse_xlsx(data: bytes) -> ParseResult:
    try:
        import openpyxl  # type: ignore
    except ImportError:
        return ParseResult(fmt="xlsx", warnings=["服务端缺少 openpyxl，无法解析 .xlsx"])
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001
        return ParseResult(fmt="xlsx", warnings=[f"xlsx 打开失败：{e}"])
    titles = list(wb.sheetnames)
    ws = wb[titles[0]]
    rows = [[("" if c is None else str(c)) for c in r] for r in ws.iter_rows(values_only=True)]
    sheet = ws.title
    wb.close()
    res = parse_table_rows(rows, "xlsx")
    # 版式摘要沿用首个工作表的结构；多表工作簿只看首页，其余表在预览里提示一句
    blocks = layout.blocks_from_rows([r for r in rows if any(x.strip() for x in r)])
    prof = layout.profile_of(blocks, header_text_col=True)
    res.layout = _layout_brief(prof, layout.regions_of(blocks, prof), blocks)
    if len(titles) > 1:
        res.warnings.append(f"工作簿有 {len(titles)} 个工作表，仅解析了「{sheet}」")
    return res


# ---------------------------------------------------------------- 入口

SUPPORTED = {
    "txt": "plain", "text": "plain", "md": "plain", "markdown": "plain",
    "csv": "csv", "tsv": "tsv",
    "json": "json",
    "docx": "docx",
    "xlsx": "xlsx",
}


def parse_document(filename: str, data: bytes) -> ParseResult:
    """按扩展名分派解析器。未知扩展名按纯文本尝试。"""
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    kind = SUPPORTED.get(ext)
    if kind is None:
        res = parse_plain(data, f"plain({ext or '未知'})")
        res.warnings.append(f"未识别的扩展名 .{ext}，已按纯文本解析")
        return res
    if kind == "plain":
        return parse_plain(data, ext)
    if kind in ("csv", "tsv"):
        return parse_csv(data, kind)
    if kind == "json":
        return parse_json(data)
    if kind == "docx":
        return parse_docx(data)
    if kind == "xlsx":
        return parse_xlsx(data)
    return parse_plain(data, ext)


def dedupe(items: list[ParsedItem]) -> tuple[list[ParsedItem], int]:
    """批内去重（同文本同角色只留一条）。"""
    seen: set[tuple[str, str]] = set()
    out: list[ParsedItem] = []
    for it in items:
        key = (it.text, it.role)
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out, len(items) - len(out)
