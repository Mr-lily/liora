"""话术文档行级分类：判断一行文字是「能念的话术」还是「文档元信息/说明条款/叙述正文」。

为什么要有它：导入器原来的唯一判据是 `len(line) >= 2`，于是页眉页脚、章节标题、
「点击这里进入后台」这类操作指引、免责声明、表格外的说明文字全部被当成话术入库。
入库之后这些行既不会被播（占着主循环游标），又会让关键词匹配落空，还会污染
「弹幕问题在话术库里找得到吗」的判断——这是导入质量差的直接来源。

判据分两类，宁可放过也不误杀：
- 硬规则（meta）：格式本身就不是话术（页码、日期、编号章节标题、URL、纯符号）。
- 软规则（doc/prose）：语气与结构是说明书或条款，不是口播。
软规则只在证据足够时才丢，避免把「这个是带节奏的话」这种短口令话术误判。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# 分类结论
KEEP = "keep"          # 话术
NOTE = "note"          # 备注式话术：剥掉前缀后仍可播
META = "meta"          # 文档元信息：页码、日期、目录、版本号等
DOC = "doc"            # 说明/条款/操作指引：不是口播
PROSE = "prose"        # 叙述正文：书面语长段
EMPTY = "empty"        # 清洗后为空或过短

# 判断为「元信息」的短标题（整行等于这些词时丢弃）
_META_HEADS = {
    "目录", "附录", "前言", "序言", "引言", "结语", "后记", "摘要", "概述", "说明", "备注",
    "注意", "提示", "警告", "免责声明", "版权声明", "版权", "版本", "版本记录", "修改记录",
    "更新记录", "修订记录", "作者", "编写人", "审核人", "日期", "时间", "适用范围", "文档说明",
    "使用说明", "操作说明", "话术库", "话术清单", "话术模板", "直播话术", "总则", "附则",
    # 手册型文档的章节名：整行等于它时没有任何可播内容，留着只会占主循环游标
    "注意事项", "注意事项说明", "前言说明", "编写说明", "使用须知", "阅读须知",
    "一、", "二、", "三、", "四、",
}

# 行首出现即视为说明/条款（后面必须紧跟冒号或直接成句）
_DOC_PREFIX = re.compile(
    r"^(?:注|备注|说明|提示|注意|警告|注意事|友情提示|温馨提示|重要|务必|切记|记住"
    r"|操作步骤|使用步骤|步骤\d*"
    r"|规则|要求|约束|约定|免责|版权|声明|参考|示例|例|附表|附件|如下图|见图|见图表)"
    r"\s*[:：]"
)
# 规章/操作语气：出现这些词且整行没有称呼与语气词，就不是口播
_DOC_SMELL = re.compile(
    r"(?:请勿|不得|禁止|必须|应该|需要先|点击|选中|勾选|输入框|下拉框|按钮|保存后|删除后"
    r"|后台|登录后|返回首页|刷新页面|若出现|如出现|若无法|如无法|本页|本功能|本系统|本文档"
    # 操作指引：口播不会说「请先确认」「下单前请」，那是写给执行人的步骤
    r"|请先|请确认|请核对|请检查|下单前|付款前|发货前|收货地址确认有误)"
)
# 规格参数标记：产品说明书/参数表用语。口播会把参数说成带语气的短句
# （「材质是304不锈钢的，特别耐用吧？」），所以这条只对无称呼无语气词的行生效
_SPEC_SMELL = re.compile(
    r"(?:采用|材质|规格|型号|尺寸为|容量为|净含量|功率|电压|重量|包装清单|执行标准"
    r"|生产日期|保质期|符合国家|适用于|支持洗碗机|支持机洗)"
)
# 叙述正文标记
_PROSE_SMELL = re.compile(
    # 「最后」在口播里常带时间词（「最后十分钟就讲四件事」），那不是书面连接词，
    # 只有后面直接跟逗号/冒号（「最后，我们来看…」）才算转场连接。
    r"(?:综上所述|因此|然而|首先|其次|最后(?=[，,：:])|本文|本章|上述|基于此|由此可见"
    # 指向文档自身：说明这是在讲「这份文档怎么用」，不是在讲话术
    r"|本手册|本指南|本规范|本方案|本节|本部分)"
)
# 手册类大标题：「直播话术手册」「运营规范」「使用指南」——整行只是一个标题
_DOC_TITLE = re.compile(
    r"^[^\s，。！？,\.!?]{2,14}(?:手册|指南|规范|说明书|文档|大纲|方案书|白皮书|培训资料)$"
)

# Word 段落样式里属于「文档骨架」的那几种：标题、副标题、题注、各级标题。
# 带这些样式的段落无论写什么都不是口播正文——它们是给人翻目录用的索引结构。
# 中文版 Word 的样式名是「标题 1」「副标题」「题注」，英文版是 Heading 1 / Subtitle / Caption，两边都认。
_SKELETON_STYLE = re.compile(
    r"^(?:title|subtitle|caption|heading\s*\d*|标题\s*\d*|副标题|题注)$", re.I
)

# 一级条目编号行：「第1条｜51块9，先把示例湿地拿下」。
# 这行的作用是让人翻索引，具体要念的内容在下一段，所以行本身不是话术。
_ITEM_HEADING = re.compile(
    r"^第\s*[0-9一二三四五六七八九十百]{1,3}\s*[条则]\s*(?:[｜|:：·、\-—]\s*)?(?P<title>\S.{0,40})$"
)

# 条目旁的标注行：【使用时机】… / 〔说给你听：…〕 / ［备注］…。
# 这类内容写给执行人看，不是给人听的。括号内必须是短标注（≤12 字、不含标点），
# 否则像「（家人们，这个价真的划算）」这种正文里的口语插话会被误判。
_BRACKET_TAG = re.compile(r"^[【〔［\[（(]\s*([^】〕］\]）)]{1,12})\s*[】〕］\]）)]")

# 章节标题：「一、开场留人（0—10分钟）：先把人对进来」「附录一　产品口径速查」
# 「表1　30条文案索引」。这类行是文档的目录骨架，没有任何一句要念。
# 必须在「剥列表序号之前」判断——导入器 clean_line 会把行首「一、」剥掉，
# 剥掉之后这条规则就再也认不出它是章节名了（这是章节标题集体混进库的直接原因）。
_SECTION_HEAD = re.compile(
    r"^(?:[一二三四五六七八九十]{1,3}\s*[、.]"
    r"|附录[一二三四五六七八九十\d]*"
    r"|附表[一二三四五六七八九十\d]*"
    r"|表\s*\d+"
    r"|第[一二三四五六七八九十\d]+[章节部分篇])"
)


def section_head_reason(raw: str) -> str:
    """这行是不是章节/附录/表格题注这类骨架标题；是则返回原因，否则空串。

    判据是「以编号开头 + 整行没有句末标点 + 不长」。章节名不会用句号收尾，
    而口播正文哪怕很短也可能带句号；宁可漏判也不能把正文当标题丢掉，
    所以这里只认这三种信号同时成立的行。
    """
    text = (raw or "").strip()
    if not text or len(text) > 40:
        return ""
    if re.search(r"[。！？!?；;]", text):
        return ""
    if _SECTION_HEAD.match(text):
        return "章节/附录标题"
    if _section_time_head(text):
        return "章节/附录标题"
    return ""


# 分栏排列的说明行：「照着念就行 ｜ 灰底小字是说给你自己听的 ｜ …」。
# 口播稿不会用竖线分栏，竖线是排版手段。没有句末标点、每段都短，才认定是排版说明。
_PIPE_SEP = re.compile(r"[｜|]")

# 行内旁白：【使用时机】是短的，但「〔说给你听：开头不报价，用…〕」这种一写就是一大段。
# 方括号里带冒号 = 作者在给执行人写注解，括号后面的内容即使是白话也不是要念的。
# 括号内不限长：旁白注解往往比正文还长，限长会整段落回库。
_SIDE_NOTE = re.compile(r"^[〔【［\[]([^〕】］\]]{0,400})[〕】］\]]")

# 「对话体」标记：口播稿在跟对面的人说话，会带疑问与征询；书面叙述段落不会。
# 只用于「长度≥45 且无称呼无语气词」这类长段落的豁免，不参与其他判定。
_DIALOG_MARK = re.compile(r"[？?]|能不能|是不是|有没有|要不要|会不会|要不要|该不该|值不值|划不划算")


# 带时间标注的章节名：「开场留人（0—10分钟）：先把人对进来」「收尾（下播前）」。
# 这类行在 Word 里可能带 Heading 样式，但导入器 clean_line 会先把行首「一、」剥掉，
# 剥完之后就只剩「开场留人（0—10分钟）：…」，靠编号认不出来了。所以这里改用
# 括号里的时间标注来认：口播正文不会用「（0—10分钟）」给整行加时间戳。
_SECTION_TIME = re.compile(r"[（(][^）)]{0,16}(?:分钟|秒|下播|开播|时段)[^）)]{0,16}[）)]")


def _section_time_head(text: str) -> bool:
    """整行像一个带时间标注的章节名，而不是一句话。"""
    t = (text or "").strip()
    if not t or len(t) > 40:
        return False
    if re.search(r"[。！？!?；;]", t):          # 章节名不用句末标点收尾
        return False
    if not _SECTION_TIME.search(t):
        return False
    return not re.search(_ADDRESS.pattern, t)   # 带称呼的是正文里的插话，不是章节名


def item_heading_title(text: str) -> str:
    """命中「第N条｜标题」时返回标题，否则返回空串。"""
    m = _ITEM_HEADING.match((text or "").strip())
    return (m.group("title") or "").strip() if m else ""


def _layout_line(text: str) -> bool:
    """是否「分栏排版说明行」：竖线分隔 ≥2 段、无句末标点、每段都不长。"""
    if re.search(r"[。！？!?]", text):
        return False
    segs = [x.strip() for x in _PIPE_SEP.split(text) if x.strip()]
    if not 2 <= len(segs) <= 5:
        return False
    return max(len(x) for x in segs) <= 25


def side_note_reason(text: str) -> str:
    """命中「〔说给你听：…〕」这类行内旁白时返回括号里的标注名，否则空串。"""
    m = _SIDE_NOTE.match((text or "").strip())
    if not m:
        return ""
    inner = m.group(1)
    # 方括号里带冒号（「说给你听：」「备注：」）定是作者旁白，且冒号前的标注名很短；
    # 没冒号的短括号走 _BRACKET_TAG；长又无冒号的可能是正文里的方括号口语（【这个价】），不在此处置。
    head = re.split(r"[:：]", inner, maxsplit=1)
    if len(head) == 2 and len(head[0].strip()) <= 12:
        return head[0].strip()
    return ""

# 口语证据分两类，分开用：
# - 称呼/人称：口播最可靠的标志，说明书里几乎不出现「宝子」「你」「咱」
# - 语气词与波浪号：口播的语感；标点 ! ? 单独不算，说明书也常用感叹号
_ADDRESS = re.compile(
    r"(?:宝子|家人们|家人们|宝宝|亲们|姐妹们|兄弟们|朋友们|大伙|各位|咱|你|您|我)"
)
# 句末标点。口播稿是短句串，一行里往往有四五句；书面段落整段就一两个长句。
# 这个差别是判断「这行能不能念」最稳的一条线——比人称、比语气词都稳，
# 因为「地址念一遍：…出发地开车过来两个来小时」这种播报型话术通篇没有「你/咱」，
# 但它确实是要念的。
_SENT_END = re.compile(r"[。！？!?]")
_TONE = re.compile(r"(?:吧|呢|啊|哦|哈|啦|呀|嘛|哟|嗯|～|~)")
# 命令式口令开头：主播对观众下指令的短句（「扣个1」「上链接」「点赞关注」）
_CMD_LEAD = re.compile(r"^(?:扣|刷|上|点|拍|抢|关注|评论区|公屏|弹幕|宝宝|宝子|家人们)")
# 行业词：只说明「跟直播有关」，不能单独证明是话术——说明书里同样会出现
_BIZ = re.compile(
    r"(?:直播间|小黄车|购物车|下单|库存|福利|优惠|链接|关注|点赞|礼物|拍下|抢|上车|开播"
    # 互动口令：「扣个1」「打在公屏」「扣666」——主播喊人用的短句，说明书里不会出现
    r"|扣|刷|打在|公屏|弹幕|评论区|666)"
)


def _spoken(text: str) -> bool:
    """是否具备口播特征：有称呼人称或语气词，或「行业词 + 感叹/疑问」。"""
    if _ADDRESS.search(text) or _TONE.search(text):
        return True
    return bool(_BIZ.search(text) and re.search(r"[！!？?]", text))


# 分句标点：句末、句内、并列都算。口播稿靠这些标点切成短句串。
_CLAUSE_SEP = re.compile(r"[。！？!?；;，,、：:]")


def _clause_chain(text: str) -> bool:
    """是否是一串短句（口播稿的形状），而不是一段长句（书面语的形状）。

    实测依据（2026-12-05，话术库 30 条 + 历史误判样本）：
    - 真正要念的话术，一行 80~150 字，切成 10~21 个分句，每句 5~8 字；
    - 被判成书面语的那些（「本产品采用进口304不锈钢材质，容量为1.5升…」），
      整行 28~49 字只有 3~5 个分句，句子本身就有十几二十字。
    判据就是分句个数：够多说明作者是按「一口气念一句」写的，那就是口播稿。
    取 8 作阈值——实测话术最低 10，误判样本最高 5，中间留了余量。
    """
    return len(_CLAUSE_SEP.findall(text or "")) >= 8

_META_PATTERNS = [
    (re.compile(r"^第\s*\d+\s*页\s*(?:[/，,]?\s*共\s*\d+\s*页)?$"), "页码"),
    (re.compile(r"^共\s*\d+\s*页$"), "页码"),
    (re.compile(r"^(?:19|20)\d{2}\s*[-/年.]\s*\d{1,2}\s*[-/月.]\s*\d{1,2}\s*日?$"), "日期"),
    (re.compile(r"^\d{1,2}\s*[:：]\s*\d{2}(?:\s*[-~]\s*\d{1,2}\s*[:：]\s*\d{2})?$"), "时间"),
    (re.compile(r"^(?:https?://|www\.)\S+$"), "网址"),
    (re.compile(r"^[\w.+-]+@[\w-]+\.[\w.]+$"), "邮箱"),
    (re.compile(r"^[\s\d\-—_=*#·•.。、，,;；:：!！?？|/\\()（）\[\]【】<>《》\"'“”‘’]+$"), "符号行"),
    (re.compile(r"^第\s*[一二三四五六七八九十百零\d]+\s*[章节部分篇]\s*\S{0,15}$"), "章节标题"),
    (re.compile(r"^[一二三四五六七八九十]{1,3}\s*[、.]\s*\S{0,12}$"), "编号短标题"),
    (re.compile(r"^[（(]\s*\d{1,2}\s*[)）]\s*\S{0,10}$"), "编号短标题"),
    (re.compile(r"^(?:(?:v|V)\s*\d+(?:\.\d+)+|版本\s*v?\s*\d+(?:\.\d+)*)", re.I), "版本号"),
    (re.compile(r"^\d{1,4}$"), "纯数字"),
    (re.compile(r"^(?:TODO|FIXME|TBD|XXX|待补充|待定|待完善)", re.I), "待办占位"),
    # 「开场话术」「产品介绍话术」这类分节名：导入器已经把「一、」剥掉了，
    # 剩下的短标题里带「话术」但没有任何口播内容，属于分节标题而非话术本身
    (re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9]{1,10}(?:话术|话术库|话术模板|脚本|文案|台词)$"), "分节标题"),
]

# 备注式前缀：剥掉后正文可用
_NOTE_PREFIX = re.compile(
    r"^(?:主播|助播|副播|主播话术|助播话术|话术|文案|台词|参考话术|示范|示例|例|"
    r"备注|说明|注|注:|答|回答|回复|客服回复)\s*[:：]\s*"
)
# 角色+冒号前缀（「助播：库存不多了」）：剥掉角色、保留正文，同时记下角色
_ROLE_PREFIX = re.compile(r"^(主播|助播|副播|主|副)\s*[:：]\s*")
# 角色标签：[主播] 【助播】 （主播）
_ROLE_TAG = re.compile(r"^[\[【（(]\s*(主播|助播|副播|主|副)\s*[\]】）)]\s*")
# 触发标签：触发：关键词 / 场景：关注
_TRIGGER_TAG = re.compile(r"^(?:触发|场景|类型|时机)\s*[:：]\s*(\S{1,8})\s*$")

_WRAP_QUOTES = [("“", "”"), ("『", "』"), ("「", "」"), ('"', '"'), ("'", "'")]


@dataclass
class Verdict:
    """一行文本的判定结果。"""

    verdict: str
    reason: str = ""
    text: str = ""          # 清洗后可用于入库的文本（NOTE 会剥前缀）
    role: str = ""          # 从角色标签推断出的角色，空表示未指定
    trigger: str = ""       # 从触发标签推断出的触发类型，空表示未指定

    @property
    def keep(self) -> bool:
        return self.verdict in (KEEP, NOTE)


def _strip_wrap_quotes(s: str) -> str:
    for left, right in _WRAP_QUOTES:
        if len(s) >= 2 and s.startswith(left) and s.endswith(right):
            inner = s[1:-1].strip()
            if len(inner) >= 2:
                return inner
    return s


def _role_from_tag(tag: str) -> str:
    return "assistant" if tag in ("助播", "副播", "副") else "anchor"


def classify_line(raw: str, min_chars: int = 4, drop_prose: bool = True,
                  style: str = "") -> Verdict:
    """判定一行原始文本。

    raw 应已去过列表序号与 markdown 标记（由 importer.clean_line 完成），
    这里不再重复处理格式前缀，只做语义判定。

    style 是 Word 段落的样式名（docx 才有）。语义判断之后仍不知道这行算什么的，
    用样式兜底：带「标题/副标题/题注」样式的段落是文档骨架，不是口播。
    """
    text = (raw or "").strip()
    if not text:
        return Verdict(EMPTY, "空行")

    # 章节/附录/题注：必须在剥序号之前看原文，剥掉「一、」就认不出来了
    sec = section_head_reason(text)
    if sec:
        return Verdict(META, sec, text=text)

    st = (style or "").strip().lower()
    if st and _SKELETON_STYLE.match(st):
        return Verdict(META, f"文档骨架样式「{style}」", text=text)

    # 角色标签与角色前缀先摘掉，剩下的正文再判性质
    role = ""
    m = _ROLE_TAG.match(text)
    if m:
        role = _role_from_tag(m.group(1))
        text = text[m.end():].strip()
    m = _ROLE_PREFIX.match(text)
    if m:
        role = role or _role_from_tag(m.group(1))
        text = text[m.end():].strip()
    m = _TRIGGER_TAG.match(text)
    if m:
        return Verdict(META, f"触发标签「{m.group(1)}」", trigger=m.group(1))

    # 方括号标注行：写在条目旁边给执行人看的说明，不是要念的内容
    m = _BRACKET_TAG.match(text)
    if m and not re.search(r"[，。！？、,.;!?]", m.group(1)):
        return Verdict(META, f"标注行「{m.group(1)}」", text=text, role=role)

    # 行内旁白：〔说给你听：…〕一写就是一大段，括号内带冒号就是作者注解
    tag = side_note_reason(text)
    if tag:
        return Verdict(DOC, f"行内旁白「{tag}」", text=text, role=role)

    text = _strip_wrap_quotes(text)
    if not text:
        return Verdict(EMPTY, "只有引号")

    bare = re.sub(r"[\s。，、！？；：,\.!\?;:]+", "", text)
    # 命令式动词开头的短行（「扣个1」「上链接」「点赞关注」）：主播喊口令的标准形态，
    # 说明书的祈使句会带上「请」「务必」这类词，已被判 DOC 拦掉，所以这里可以放心放行
    if len(bare) < min_chars and _CMD_LEAD.match(text):
        return Verdict(KEEP, f"命令式口令({len(bare)}字)", text=text, role=role)
    if len(bare) < min_chars:
        # 过短的整行几乎都是标题或序号；但带口播特征的两三字口令（如「上链接」「扣个1」）要留
        if (_ADDRESS.search(text) or _TONE.search(text) or _BIZ.search(text)) and len(bare) >= 2:
            return Verdict(KEEP, f"短口令({len(bare)}字)", text=text, role=role)
        return Verdict(META, f"过短({len(bare)}字)", text=text, role=role)

    if text in _META_HEADS:
        return Verdict(META, "文档小标题", text=text, role=role)

    if _ITEM_HEADING.match(text):
        return Verdict(META, "条目编号行", text=text, role=role)

    if _layout_line(text):
        return Verdict(DOC, "分栏说明行", text=text, role=role)

    for pattern, why in _META_PATTERNS:
        if pattern.match(text):
            return Verdict(META, why, text=text, role=role)

    if _DOC_TITLE.match(text):
        return Verdict(META, "文档标题", text=text, role=role)

    # 备注式话术：剥前缀后如果还够长就保留
    m = _NOTE_PREFIX.match(text)
    if m:
        rest = text[m.end():].strip()
        if len(rest) >= max(2, min_chars - 1) and _spoken(rest):
            return Verdict(NOTE, "剥掉备注前缀", text=rest, role=role)
        return Verdict(DOC, "备注/说明而非话术", text=text, role=role)

    if _DOC_PREFIX.match(text) and not _spoken(text):
        return Verdict(DOC, "说明性前缀", text=text, role=role)

    spoken = _spoken(text)
    # 规章语气：没有称呼人称就一定不是口播；只有语气词（「吧」「呢」）不足以豁免
    if _DOC_SMELL.search(text) and not _ADDRESS.search(text):
        return Verdict(DOC, "操作/规章语气", text=text, role=role)

    if drop_prose:
        if _PROSE_SMELL.search(text) and not spoken:
            return Verdict(PROSE, "叙述正文语气", text=text, role=role)
        # 规格参数句：说明书/参数表用语，没有任何称呼与语气词就不可能是口播
        if _SPEC_SMELL.search(text) and not _ADDRESS.search(text) and not _TONE.search(text):
            return Verdict(PROSE, "规格参数句", text=text, role=role)
        # 长且无口播特征：书面段落。阈值 45 字——口播单句极少超过这个长度，
        # 而产品参数描述、条款正文普遍在 60 字以上。
        # 但带疑问的段落是在跟观众对话（「一张卡能不能全家用？」），口播稿里常见，
        # 不能当书面语丢掉——这类段落往往通篇没「你/咱」，靠人称豁免不了。
        # 同理，信息播报型话术（「地址念一遍：…」「观景点离酒店不远，…」）也是纯陈述句，
        # 一样没有人称和语气词，但主播就是要照念。这类靠句读区分：口播是短句串，
        # 一行七八句、每句六七个字；书面段落一整段只有一两个长句。
        if (len(text) >= 45 and not _ADDRESS.search(text) and not _TONE.search(text)
                and not _DIALOG_MARK.search(text) and not _clause_chain(text)):
            return Verdict(PROSE, f"书面长句({len(text)}字无口播特征)", text=text, role=role)

    return Verdict(KEEP, "", text=text, role=role)
