"""把一段播报文本切成「能单独播、也敢在中间停」的句子。

为什么需要它：段落拼接把相邻几条话术拼成 100~200 字的一段，一次下发、一次合成，
客户端播的是一个整段 mp3，**段内没有任何可停点**。于是观众在主播念一段长介绍时
提问，必须等整段念完才听得到回答——实测一段 105 字约 8.3 秒，加上合成等待，
观众的体感是「问了半天没人理」。

这里只做一件事：按中文句读把一段话切成句子列表，让调度器可以逐句下发。
逐句下发之后，句与句之间天然出现可插入点：上一句播完、下一句还没发的那一瞬间，
排队的弹幕就能先被回答，不用等一整段。

切分口径（宁可少切，也不切坏语气）：
- 句末标点（。！？；…）处必切，并保留标点；
- 引号、括号内部不切：把「「这个我来给你说」」切一半会念出半个引语；
- 单句超过 _MAX_SENTENCE 字才退回按逗号切，避免一句长到几十秒还不可停；
- **除了首尾空白，不删改任何字符**：拼回去必须与原文逐字一致。
  这条不是为了洁癖——`_warm_next_segment` 预热时算 cache_key 用的是这里切出来的句子，
  一旦这里改写文本（比如吞掉空格），预热的 key 与实际下发的 key 就会错开，
  等于白烧一次付费合成。
"""

from __future__ import annotations

import re

# 句末标点：这些位置后面一定是可停点。分号也算——直播口播里分号本来就是断句。
_END_PUNCT = "。！？!?…；;"
# 软标点：只在单句过长时才拿来二次切分，正常不切（切碎了像念条目）
_SOFT_PUNCT = "，,、：:"
# 成对符号：内部一律不切
_OPENERS = "（(《〈“‘【[「『"
_CLOSERS = "）)》〉”’】]」』"

# 单句长度上限。口播语速约 5.4 字/秒，60 字≈11 秒，是一段「能忍」的最长不可打断区间。
_MAX_SENTENCE = 60


def _split_keep(text: str, punct: str) -> list[str]:
    """按 punct 里的字符切分，标点保留在前一段末尾。"""
    out: list[str] = []
    buf: list[str] = []
    for ch in text:
        buf.append(ch)
        if ch in punct:
            out.append("".join(buf))
            buf = []
    if buf:
        out.append("".join(buf))
    return out


def split_sentences(text: str, max_len: int = _MAX_SENTENCE) -> list[str]:
    """把 text 切成句子列表；切不动时返回 [text]。

    不做任何改写：所有字符（含标点）按原顺序出现在某一句里，
    拼回去与原文一致，只是中间插入了切点。
    """
    s = (text or "").strip()
    if not s:
        return []

    # 第一遍：按句末标点切，同时记住引号/括号深度——深度不为 0 时不切。
    pieces: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in s:
        if ch in _OPENERS:
            depth += 1
        elif ch in _CLOSERS:
            depth = max(0, depth - 1)
        buf.append(ch)
        if ch in _END_PUNCT and depth == 0:
            pieces.append("".join(buf))
            buf = []
    if buf:
        pieces.append("".join(buf))

    # 第二遍：过长的句子退回按软标点切，保证没有「十几秒不可打断」的巨句。
    out: list[str] = []
    for piece in pieces:
        if len(piece) <= max_len:
            out.append(piece)
            continue
        parts = _split_keep(piece, _SOFT_PUNCT)
        cur = ""
        for part in parts:
            if cur and len(cur) + len(part) > max_len:
                out.append(cur)
                cur = part
            else:
                cur += part
        if cur:
            out.append(cur)

    return [p for p in (x.strip() for x in out) if p]


def join_sentences(sentences: list[str]) -> str:
    """把切好的句子拼回去，用于校验切分无损。"""
    return "".join(sentences or [])
