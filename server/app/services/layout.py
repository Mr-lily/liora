"""文档版式探测：先看整份文档的结构，再决定怎么切，而不是逐行猜。

为什么要有这一层：`classify_line` 是「单行判官」——它只看这一行写了什么，
看不到这行在文档里的位置、前后邻居、属于哪个区段。于是同一句话出现在
「正文段落」和「制作说明」里会得到同一个判定，而一份真实口播稿是有结构的：
标题 → 使用说明 → 正文区（可能按「第N条」分条）→ 附录速查表。

这一层只做四件不涉及语义的事：
1. 把 docx / xlsx / csv / txt 统一成 `Block` 序列（段落块 / 单元格块），保住文档顺序；
2. 探测版式指纹：有没有条目锚点、骨架样式占比、表格是「话术容器」还是「数据表」；
3. 按章节标题把文档切成 前置区 / 正文区 / 附录区；
4. 给每个块标上所在区段与表格角色，供切分层使用。

语义判定仍归 `classify.py`，切分仍归 `importer.py`。这一层不判断「像不像话术」，
只回答「这个块在文档结构里处于什么位置」——结构比文本特征可靠。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 区段
FRONT = "front"        # 前置区：标题、使用说明、制作要求
BODY = "body"          # 正文区：真正要念的内容
ADVISORY = "advisory"  # 只给主播自己看的章节：注意事项、合规红线、提词卡、节奏表、信息来源
APPENDIX = "appendix"  # 附录区：口径速查、待确认清单

# 表格角色
TBL_SCRIPTS = "scripts"    # 话术容器：单列，单元格里是整段要念的话
TBL_DATA = "data"          # 数据表：商品表、索引表、节奏表
TBL_QA = "qa"              # 问答表：「家人问 | 你答」，只有答列要念
TBL_COLUMN = "column"      # 带显式「内容」列的表格

# 段落样式里的文档骨架（中文版 Word 是「标题 1」「副标题」「题注」）
_SKELETON_STYLE = re.compile(
    r"^(?:title|subtitle|caption|heading\s*\d*|标题\s*\d*|副标题|题注)$", re.I
)

# 前置区章节名：「使用说明」「开播前须知」
_FRONT_HEAD = re.compile(r"(?:使用说明|使用须知|阅读须知|前言|序言|编写说明|文档说明|修订记录|版本记录)")
# 附录区章节名：「附录一　产品口径速查」
_APPENDIX_HEAD = re.compile(r"^(?:附录|附表|附注|附件|参考资料|口径速查|速查表)")
# 正文章节名：「一、开场留人（0—10分钟）」
_BODY_HEAD = re.compile(r"^[一二三四五六七八九十]{1,3}\s*[、.]")
# markdown 标题前缀，纯文本导入时先剥掉再判章节
_MD_PREFIX = re.compile(r"^#{1,6}\s*")

# 「只给主播自己看」的章节名。这些章节的口语化程度和正文一模一样——作者就是在
# 用大白话写给自己或执行人看（「不做假背书：没真买别说"我自己囤了两张"」），
# 单行语义永远判不出，只能靠章节位置整体排除。
# 「贴镜头边」「说给你自己听」「别念」是这类章节的常见尾注，一并认。
_ADVISORY_HEAD = re.compile(
    r"(?:注意事项|合规红线|红线|提词卡|节奏表|速查卡|信息来源|待核项"
    r"|说给你自己听|给你看的|别念|贴镜头边|开播前要)"
)

# 问答表的两列表头：「家人问 | 你答」
_QA_ASK = re.compile(r"(?:问|提问|问题|弹幕|话术)")
_QA_ANSWER = re.compile(r"(?:答|回答|回复|应对)")

# 整行被引号包住的排版约定：作者用引号标出「这一句要念」，与作者旁白区分开。
# 后台核对版整份正文都在单列单元格里，靠换行分行，每行都带引号。
_QUOTE_PAIRS = (("“", "”"), ("「", "」"), ("『", "』"), ('"', '"'), ("'", "'"))

# 单列单元格平均字数达到这个值，才可能是「一个单元格装一整段话」的话术容器。
# 实测：话术容器单元格 200–870 字，数据表单列单元格（「2天1晚 · 双人6餐」）不到 20 字。
_SCRIPT_CELL_MIN_CHARS = 60
# 表格承载的字数达到段落区这个比例，且绝对值超过 300 字，才认定「正文主要写在表格里」
_TABLE_BODY_RATIO = 0.8
_TABLE_BODY_MIN_CHARS = 300

# 标签式行文：「最强钩子：双人份，早中晚都在咱这儿吃」——冒号前是作者的分类标签。
# 这类标签来自文档编写术语，不像主播会念出来的话；但也可能是「先记住一句：…」这种口播，
# 所以只降置信度、不直接丢，交给人在预览里确认。
_LABEL_LINE = re.compile(r"^([^\s：:，。！？!?]{2,6})\s*[:：]\s*(\S.{6,})$")
_DOC_TERMS = frozenset("""
钩子 背书 规范 要点 逻辑 原则 禁忌 雷区 边界 口径 目标 节奏 转化 话术 脚本
设计 意图 注意 提示 技巧 策略 定位 人群 场景 卖点 痛点 打法 心法 承接 铺垫
过渡 收尾 开场 主推 备用 核心 重点 原则 对比 异议 逼单 留人 互动 引流
""".split())


@dataclass
class Block:
    """一段可判定的文本：来自 docx 段落，或来自表格单元格。"""

    kind: str                    # "p" 段落 / "cell" 单元格
    text: str
    style: str = ""              # 段落样式名（单元格为空）
    table: int = -1              # 所属表序号（-1 = 不在表里）
    row: int = -1
    col: int = -1
    cols: int = 0                # 所属表的列数
    index: int = -1              # 在 Block 序列中的位置


@dataclass
class Profile:
    """文档级版式指纹。"""

    anchored: bool = False           # 存在「第N条」条目锚点
    skeleton_blocks: int = 0         # 带骨架样式的段落数
    head_blocks: int = 0             # 被认成章节标题的段落数（含纯文本里带编号的标题）
    para_chars: int = 0              # 段落区总字数
    table_script_chars: int = 0      # 单列长单元格总字数（可能是话术容器）
    table_data_cells: int = 0        # 数据表的单元格数
    body_in_tables: bool = False     # 正文主要写在表格里
    table_roles: dict[int, str] = field(default_factory=dict)
    answer_cols: dict[int, int] = field(default_factory=dict)   # 问答表：表序号 → 答列下标
    warnings: list[str] = field(default_factory=list)


@dataclass
class Region:
    """区段：一段连续的块，用 kind 说明它是前置区、正文区还是附录区。"""

    kind: str
    start: int
    end: int


# ---------------------------------------------------------------- 构造 Block

def blocks_from_docx(doc) -> list[Block]:
    """按文档实际顺序把段落与表格单元格展开成 Block 序列。

    必须按顺序：判断「这段在说明区还是正文区」依赖位置，分开取段落和表格就丢了位置。
    """
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    out: list[Block] = []
    ti = -1
    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            p = Paragraph(child, doc)
            text = (p.text or "").strip()
            if not text:
                continue
            try:
                style = (p.style.name or "").strip()
            except Exception:  # noqa: BLE001  手工拼的 docx 可能没有 style
                style = ""
            out.append(Block(kind="p", text=text, style=style))
        elif child.tag == qn("w:tbl"):
            ti += 1
            try:
                table = Table(child, doc)
                rows = [[(c.text or "").strip() for c in r.cells] for r in table.rows]
            except Exception:  # noqa: BLE001  损坏的表格跳过，不影响其他内容
                continue
            if not rows or not rows[0]:
                continue
            cols = len(rows[0])
            for ri, row in enumerate(rows):
                for ci, cell in enumerate(row):
                    if not cell:
                        continue
                    out.append(Block(kind="cell", text=cell, table=ti, row=ri, col=ci, cols=cols))
    for i, b in enumerate(out):
        b.index = i
    return out


def blocks_from_rows(rows: list[list[str]]) -> list[Block]:
    """把二维表（csv/xlsx）展开成 Block 序列，单列即话术容器。"""
    out: list[Block] = []
    rows = [[(c or "").strip() for c in r] for r in rows]
    rows = [r for r in rows if any(r)]
    if not rows:
        return out
    cols = len(rows[0])
    for ri, row in enumerate(rows):
        for ci, cell in enumerate(row):
            if not cell:
                continue
            out.append(Block(kind="cell", text=cell, table=0, row=ri, col=ci, cols=cols))
    for i, b in enumerate(out):
        b.index = i
    return out


def blocks_from_lines(lines: list[str]) -> list[Block]:
    """纯文本一行一块。"""
    out = [Block(kind="p", text=x.strip()) for x in lines if x.strip()]
    for i, b in enumerate(out):
        b.index = i
    return out


# ---------------------------------------------------------------- 探测版式

def profile_of(blocks: list[Block], *, header_text_col: bool = False) -> Profile:
    """从 Block 序列算出文档级版式指纹。"""
    prof = Profile()

    # 每张表的行数、列数、单元格字数，用来判表格角色
    cells: dict[int, list[Block]] = {}
    for b in blocks:
        if b.kind == "cell":
            cells.setdefault(b.table, []).append(b)

    for ti, group in cells.items():
        cols = group[0].cols if group else 0
        if cols == 1:
            avg = sum(len(x.text) for x in group) / len(group)
            if avg >= _SCRIPT_CELL_MIN_CHARS:
                prof.table_roles[ti] = TBL_SCRIPTS
                prof.table_script_chars += sum(len(x.text) for x in group)
            else:
                prof.table_roles[ti] = TBL_DATA
                prof.table_data_cells += len(group)
            continue
        ans = _qa_answer_col(group, cols)
        if ans is not None:
            prof.table_roles[ti] = TBL_QA
            prof.answer_cols[ti] = ans
            continue
        prof.table_roles[ti] = TBL_DATA
        prof.table_data_cells += len(group)

    if header_text_col:
        for ti in list(prof.table_roles):
            prof.table_roles[ti] = TBL_COLUMN

    for b in blocks:
        if b.kind != "p":
            continue
        prof.para_chars += len(b.text)
        if _SKELETON_STYLE.match(b.style):
            prof.skeleton_blocks += 1
        elif _is_heading_block(b) and _BODY_HEAD.match(_heading_text(b)):
            prof.head_blocks += 1
        if item_heading_text(b.text):
            prof.anchored = True

    prof.body_in_tables = (
        prof.table_script_chars >= _TABLE_BODY_MIN_CHARS
        and prof.table_script_chars >= prof.para_chars * _TABLE_BODY_RATIO
    )
    return prof


def _qa_answer_col(group: list[Block], cols: int) -> int | None:
    """识别「家人问 | 你答」这类问答表，返回「答」列下标；不是问答表返回 None。

    只认两列的问答表：问列往往很短（「春节能用吗？」），答列才是要念的话。
    不做这一层的话，整张问答表会按「多列数据表」被判掉，问答话术全部丢失。
    """
    if cols != 2:
        return None
    head = {b.col: b.text.strip() for b in group if b.row == 0}
    if len(head) < 2:
        return None
    ask, ans = head.get(0, ""), head.get(1, "")
    if _QA_ASK.search(ask) and _QA_ANSWER.search(ans):
        return 1
    return None


def is_quoted(text: str) -> bool:
    """整行是否被一对引号包住（作者用它标「这一句要念」）。

    只用来看「首尾引号成对」这一排版约定，不判断内容。首尾都是引号但字符不配对
    （半角引号在 Word 里常被统一成同一字符）也算——排版工具改写过引号很常见。
    """
    t = (text or "").strip()
    if len(t) < 6:
        return False
    for left, right in _QUOTE_PAIRS:
        if t.startswith(left) and t.endswith(right) and len(t) > len(left) + len(right):
            return True
    return False


def item_heading_text(text: str) -> str:
    """「第1条｜先别划走，对个号」→ 返回条目标题；不是条目锚点则空串。"""
    m = re.match(
        r"^第\s*[0-9一二三四五六七八九十百]{1,3}\s*[条则]\s*(?:[｜|:：·、\-—]\s*)?(?P<title>\S.{0,40})$",
        (text or "").strip(),
    )
    return (m.group("title") or "").strip() if m else ""


def _heading_text(b: Block) -> str:
    """块的文本，去掉 markdown 井号前缀。

    纯文本/markdown 导入时，「## 一、开场话术」带井号，章节判定认不出前面的编号；
    剥掉井号后它和 Word 里的「一、开场话术」是同一种东西，才能一起切区段。
    """
    return _MD_PREFIX.sub("", (b.text or "").strip())


def _is_heading_block(b: Block) -> bool:
    """这个块是不是章节级标题（决定区段切换）。"""
    if b.kind != "p":
        return False
    if _SKELETON_STYLE.match(b.style):
        return True
    from .classify import section_head_reason

    return bool(section_head_reason(_heading_text(b)))


# ---------------------------------------------------------------- 区段划分

def regions_of(blocks: list[Block], prof: Profile) -> list[Region]:
    """按章节标题切出前置区 / 正文区 / 附录区。

    规则：
    - 有「第N条」锚点或骨架样式的结构化稿子，第一个正文章节标题之前算前置区；
      附录标题之后算附录区。
    - 没有任何标题信号的纯文本，整篇算正文区（老行为不能变）。
    """
    structured = prof.anchored or prof.skeleton_blocks > 0 or prof.head_blocks >= 2
    if not structured:
        return [Region(BODY, 0, len(blocks))]

    regions: list[Region] = []
    current = FRONT
    start = 0
    saw_body_head = False

    for b in blocks:
        if not _is_heading_block(b):
            continue
        text = _heading_text(b)
        nxt = current
        if _APPENDIX_HEAD.match(text):
            nxt = APPENDIX
        elif _ADVISORY_HEAD.search(text):
            nxt = ADVISORY
        elif _BODY_HEAD.match(text) or (prof.anchored and item_heading_text(text)):
            # 「一、开场留人」是正文章节的开始；有锚点的稿子里第一个「第N条」也可信
            if not _FRONT_HEAD.search(text):
                nxt = BODY
                saw_body_head = True
        elif _FRONT_HEAD.search(text):
            nxt = FRONT
        if nxt != current:
            regions.append(Region(current, start, b.index))
            current = nxt
            start = b.index

    regions.append(Region(current, start, len(blocks)))
    # 一个正文章节都没认出来的结构化文档，退回「整篇正文」，避免把内容全划进前置区
    if not saw_body_head and not any(r.kind == BODY for r in regions):
        return [Region(BODY, 0, len(blocks))]
    return [r for r in regions if r.end > r.start]


def region_at(regions: list[Region], index: int) -> str:
    for r in regions:
        if r.start <= index < r.end:
            return r.kind
    return BODY


# ---------------------------------------------------------------- 置信度信号

def label_line(text: str) -> bool:
    """是否「短标签：后半句」的作者标签行，且标签来自文档编写术语。

    命中只是「可疑」，用于降置信度交给人确认，不直接判死——「先记住一句：咱家
    所有套餐都是双人份」也是这个形状，但它确实是口播。
    """
    m = _LABEL_LINE.match((text or "").strip())
    if not m:
        return False
    return m.group(1) in _DOC_TERMS
