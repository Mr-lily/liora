"""公开资料检索：仅调用部署者明确指定的授权 API，不抓网页搜索结果或自动切换供应商。"""

from __future__ import annotations

import asyncio
import json
import logging
from urllib.parse import urlsplit
from .settings_store import provider_url, provider_auth
import re
import time
from dataclasses import dataclass

import httpx

log = logging.getLogger("ailive.websearch")

_TIMEOUT = 4.5
_CACHE_TTL = 600.0
_CACHE_MAX = 200

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
# 中文停用字：参与切词但几乎不含信息量，出现在 bigram 里就把这个 bigram 丢掉
_STOP = set("的了呢吗啊呀吧嘛么是有和与及在离多远近这那我你他她它们个就都也很还")
# 疑问句式里的套话，检索前整段剔除，否则会拿「有多远」当关键词去搜
_FILLER = re.compile(
    r"(有多远|多远|多长时间|多久|多长|多少|多少钱|怎么走|怎么去|怎么样|怎么办|怎么|"
    r"请问|问一下|问下|想问|想知道|能不能|可不可以|可以|麻烦|帮忙|帮我|这个|那个|一下|"
    r"有没有|是不是|吗|呢|吧|呀|啊)"
)
# 泛行业词：只靠它们命中不算「相关」，否则「酒店离湖边多远」会搜出携程首页这种噪声
_GENERIC = {
    "酒店", "民宿", "宾馆", "住宿", "房间", "客房", "价格", "价钱", "多少", "预订", "预定",
    "旅游", "旅行", "景区", "景点", "门票", "地址", "电话", "服务", "设施", "前台",
    "附近", "地方", "周边", "周围", "什么", "怎么", "可以",
}

_MIN_RELEVANCE = 0.34

# 「本店属性」类问题：问的是这家店自己的情况（离哪多远、有没有停车位、几点退房）。
#
# 这类问题**不该送去公网检索**，原因是原理性的：网上没有「本店」这个东西。
# 拿「酒店离湖边有多远」去搜，搜索引擎只会返回别家酒店、别处房源的广告
# （实测头三条是「某出租房离湖边若干英里」这种别人的房源），
# 而模型看到「检索结果」这个身份，会把它当成本店事实，答出「咱们酒店离湖边 12 英里」——
# 比不搜更糟：不搜是不知道，搜了是自信地编。
#
# 这类问题的答案只能在两个地方：话术库（已配的店内信息）、店里的人。
# 两者都没有时，诚实说「没查到」才是对的。
_PROPERTY_SELF = re.compile(r"(咱们|我们|咱家|你们|你家|这家|本店|店内|店里|这儿|这里|房间|客房|房型)")
_PROPERTY_RULE = re.compile(
    r"(停车场|车位|停车|退房|入住|早餐|早饭|宵夜|发票|押金|宠物|加床|热水|"
    r"包间|大床|标间|双床|隔音|打扫|床单|毛巾|拖鞋|洗漱|"
    r"开业|开张|装修|装潢|翻新|翻修|营业时间)"
)
_PROPERTY_ENTITY_FACT = re.compile(
    r"(?:酒店|民宿|宾馆|客栈).{0,10}(?:开业|开张|装修|装潢|翻新|翻修|地址|位置|电话|几几年|哪年|停车|早餐|营业)"
)
# 通用常识（空调为什么结霜、网络掉线怎么办）不能只凭一个设备词归为本店参数。
_PROPERTY_AMENITY = re.compile(r"^(?:请问\s*)?(?:有|有没有|是否有|配|提供)\s*(?:空调|网络|无线网|wi-?fi)", re.I)
_EXPLICIT_STORE = re.compile(r"(咱家|你家|这家|本店|这家店|店内|店里)")
_PROPERTY_OFFER = re.compile(
    r"(补差(?:价|多少|多少钱|怎么算|几)|"
    r"(?:这个|这款|这张|本)[的 ]*(?:套餐|团购|房券|券).{0,18}"
    r"(?:多少钱|多少|价格|加钱|加价|收费|订|预约|核销|能用|可用|有效期|退款)|"
    r"(?:周末|周[六日天]|星期[六日天]|节假日).{0,10}"
    r"(?:加多少钱|加钱|加价|补差|有房|能订|可以订|还能订|能约|能用|可用)|"
    r"(?:住|订)?(?:[一两三四五几]|\d+)晚.{0,6}(?:多少钱|什么价|价格))"
)
# 问「本地/景区/城市」的公共事实：这类检索才有意义，网上真的有。
# 「酒店离湖边有多远」这类没有主语的问题，问的仍然是本店：距离的终点是「酒店」，
# 而公网上不存在这家酒店。所以「距离 + 指代本店的词」也归入本店属性。
_DISTANCE_ASK = re.compile(r"(离|距|到|去).{0,10}(多远|多久|多长时间|怎么走|怎么去)")
_REFERS_SELF = re.compile(r"(酒店|民宿|宾馆|客栈|住处|咱|咱家|这儿|这里)")

_PUBLIC_FACT = re.compile(
    r"(有什么好玩|好玩|怎么玩|值得去|值得|几月去|什么季节|天气|气候|特产|小吃|美食|"
    r"历史|由来|传说|多高|多大面积|面积|海拔|门票多少钱|开放时间|几点开门)"
)


def is_property_question(text: str) -> bool:
    """这句弹幕问的是不是「本店自己的情况」。

    是则不检索：公网没有本店信息，搜到的必然是别人的店。
    注意判定顺序——先看是不是问公共事实，再退回本店视角。
    「青湖有什么好玩的」虽然也带「青湖」，但那是公共事实，可以查。
    """
    t = (text or "").strip()
    if not t:
        return False
    if _EXPLICIT_STORE.search(t) or _PROPERTY_OFFER.search(t) or _PROPERTY_ENTITY_FACT.search(t):
        return True
    if _PUBLIC_FACT.search(t):
        return False
    if _DISTANCE_ASK.search(t) and _REFERS_SELF.search(t):
        return True
    return bool(_PROPERTY_SELF.search(t) or _PROPERTY_RULE.search(t) or _PROPERTY_AMENITY.search(t))


def _clean(html: str) -> str:
    return _WS.sub(" ", _TAG.sub("", html or "")).strip()


def _bigrams(text: str) -> set[str]:
    """取 2 字滑窗，丢掉含停用字的组合。中文检索的相关性判定靠它。"""
    s = re.sub(r"[^\u4e00-\u9fff]", "", text or "")
    return {s[i:i + 2] for i in range(len(s) - 1) if s[i] not in _STOP and s[i + 1] not in _STOP}


def build_query(text: str) -> str:
    """把一句弹幕洗成检索式：去掉疑问套话和标点，保留实词。"""
    t = _FILLER.sub(" ", text or "")
    t = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", " ", t).strip()
    return t or (text or "").strip()


def _relevant(query: str, hit_title: str, hit_snippet: str) -> bool:
    """结果是否真的在讲这个问题。

    两道闸门：
    1. 问题实词的 bigram 有多大比例出现在结果里，低于阈值说明搜到的是同形异义词
       （「青湖」→「青湖」这种），喂给模型只会让它编得更自信；
    2. 命中的 bigram 里至少有一个不是泛行业词，否则「酒店离湖边多远」靠「酒店」
       两个字就能把携程首页判成相关——那是噪声，不是答案。
    """
    grams = _bigrams(query)
    if not grams:
        return True
    blob = (hit_title or "") + (hit_snippet or "")
    matched = {g for g in grams if g in blob}
    if len(matched) / len(grams) < _MIN_RELEVANCE:
        return False
    specific = [g for g in matched if g not in _GENERIC]
    return bool(specific)


@dataclass
class SearchHit:
    title: str
    snippet: str
    url: str = ""

    def as_context(self) -> str:
        """给大模型看的一行事实：带上来源标题，不要链接（念出来没人听得懂）。

        为什么必须带标题：摘要单独看像答案，标题才暴露它出自谁。实测问「酒店离湖边有多远」，
        检索到的摘要「官网联合预订，携程酒店提供…」被判读成描述本店；而标题是
        「某出租房离湖边若干英里」——那是别人家的房源。模型看到标题就不会张嘴答。
        """
        title = _WS.sub(" ", (self.title or "").strip())
        body = _WS.sub(" ", (self.snippet or "").strip())
        if title and body and title not in body:
            return f"{title}：{body}"[:180]
        return (body or title)[:180]


def format_facts(hits: list[SearchHit]) -> str:
    """把检索结果压成一段给 prompt 用的事实文本；重复摘要会占满上下文，去重。"""
    seen: set[str] = set()
    lines: list[str] = []
    for h in hits:
        line = h.as_context()
        # 去重键用摘要本身而不是带标题的整行：同一段摘要在不同站点标题下重复出现
        # 是搜索结果的常态，整行比对识别不出来，模型会看到同一段话被讲三遍。
        key = _WS.sub(" ", (h.snippet or h.title or ""))[:40]
        if not line or key in seen:
            continue
        seen.add(key)
        lines.append(line)
    return "；".join(lines)


_SENTENCE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?")

# 海外房源的度量单位。国内直播间念出「离湖边 12 英里」「$120」会当场出戏，
# 而且那多半是别人家房源的信息，跟本店毫无关系。
_FOREIGN_UNIT = re.compile(r"(英里|英尺|码|美元|美金|欧元|英镑|日元|千克磅|磅)")

# 明显是站点自我介绍、SEO 元描述、预订入口的句子：它们讲的是「这个网站有什么」，
# 不是「这个问题的答案」。实测「示例山离酒店多远」挑出来的就是
# 「某预订站为您提供…大量住宿预订」，念出去等于没说。
_SITE_BOILER = re.compile(
    r"(为您提供|官网联合预订|预订价格|价格查询|酒店预订|篇点评|用户真实点评|"
    r"旅游门户|全攻略|更多相关|点击查看|详情请|版权所有|下载APP|小编)"
)
# 别人的提问不是答案。实测「附近有吃饭的地方吗」挑出了
# 「附近吃饭的地方?」——一条论坛帖标题，念出来像在学观众说话。
_ASKING = re.compile(r"[?？]\s*$|请问|求推荐|有没有人知道")
# 「回答型」信号：距离、时长、数量、方位。答案通常长这样。
_ANSWER_SIGNAL = re.compile(r"(公里|千米|米|分钟|小时|步行|车程|直线距离|路程|位于|附近|旁边|对面|门口)")


# 词典释义、名词解释：实测「附近有吃饭的地方吗」抽出了
# 「1.靠近，离某地不远的周边地方，通常指5公里以内的周边地区」——
# 它在解释「附近」这个词，不是回答「这儿有没有吃饭的地方」。
# 词典条目：实测「附近有吃饭的地方吗」抽出了「附近，汉语词语，拼音fù jìn，词性包含…」——
# 它在解释「附近」这个词怎么写怎么读，跟「这儿有没有吃饭的地方」毫无关系。
# 判据是条目特征（不是开头，因为「附近，汉语词语…」的词典特征在句中）。
_DICT_ENTRY = re.compile(
    r"(汉语词语|汉语词汇|拼音[fF]?|词性|部首|笔画|释义|造句|反义词|近义词|"
    r"网络解释|基本解释|引证解释)"
)
_DEFINITION = re.compile(
    r"^(\d+[.、])?\s*(指|泛指|意思是|释义|通常指|读音|拼音|笔画)|"
    r"^(靠近|临近|周边地方|不远的周边)|通常指.*范围内|"
    # 词典条目的典型写法：「形容词义指离某地相距不远的周边区域，如"附近地区"」
    r"(义指|意即|即指|如[“\"'].{1,12}[”\"']$)|邻近地区"
)
# 句子首尾的残留标点、序号、括号、波浪号：念出来会变成「点，停车场…」
_EDGE = " .。~～，,、:：;；!！?？【】[]()（）<>《》…·-—_"
# 检索摘要里常见「标题.正文」的拼接痕迹（「地图.淳安(杭州)」），
# 以及被截断留下的半截括号。这种片段念出来是乱的，直接判为不可用。
_GARBLED = re.compile(r"[.。]\s*[\u4e00-\u9fff]{1,4}\s*[.。]|【[^】]*$|[（(][^）)]*$")
_LEAD_NUM = re.compile(r"^\s*(\d+[.、)）]|[一二三四五六七八九十][.、])\s*")


def _tidy(sentence: str) -> str:
    """去掉句子首尾的序号、残留标点；不改动中间的任何一个字。"""
    t = _LEAD_NUM.sub("", sentence.strip())
    return t.strip(_EDGE)


def _answerish(sentence: str) -> bool:
    return bool(_ANSWER_SIGNAL.search(sentence)) or bool(re.search(r"\d", sentence))


def best_fact(query: str, hits: list[SearchHit], max_chars: int = 80) -> str:
    """从检索结果里挑出「最可能在回答这个问题」的那一句，供直接播报。

    存在理由：没接真实大模型时，`_maybe_llm_reply` 只能拿到模板句，检索到的事实
    会被丢掉。可事实本身往往就是答案（「距离示例山庄的直线距离为 2.96 公里」），
    挑一句念出来，比让主播说「这个咱直播间就有」强得多。

    挑选规则（按优先级）：
    1. 站点自我介绍、SEO 元描述、别人的提问，一律不要 —— 它们看上去「跟问题有关」，
       实际一个答案都没有，念出去比沉默更糟；
    2. 在剩下的句子里，先按「与问题的 bigram 重合」排，再给「像答案的句子」
       （含距离/时长/数字/方位）加权；
    3. 整句必须是原文，不拼接、不改写，避免造出没出现的内容。
    """
    grams = _bigrams(query)
    best = ""
    best_score = -1.0
    for h in hits:
        for raw in _SENTENCE.findall(h.snippet or h.title or ""):
            s = _tidy(_WS.sub(" ", raw))
            if len(s) < 8:
                continue
            if (_SITE_BOILER.search(s) or _ASKING.search(s)
                    or _DEFINITION.search(s) or _DICT_ENTRY.search(s)):
                continue
            if _GARBLED.search(s):
                continue
            # 只有「像答案」的句子才有资格被念出来。这一条是硬门槛，不是加权：
            # 宁可这次说「这个我这儿没查到」，也不要念一句「靠近，离某地不远的
            # 周边地方」——观众听到的会是主播在背词典，比不回答更掉分。
            if not _answerish(s):
                continue
            score = sum(1 for g in grams if g in s) / max(1, len(grams))
            if score > best_score:
                best, best_score = s, score
    if not best:
        return ""
    if len(best) > max_chars:
        best = best[:max_chars].rstrip("，,、") + "。"
    return best


# 广告/预订页标题里的词：出现就说明这句是商家在卖房，不是在回答「有多远」。
# 只留「这段文字是在卖东西」的词。别把「别墅/公寓/度假村」算进来：
# 「距离示例山庄的直线距离为 2.96 公里」是真答案，那三个字只是地名。
_AD_SMELL = re.compile(r"(预订|预定|携程|攻略|租赁|价格|优惠|特价|抢购|广告|热线)")


def clear_answer(query: str, hits: list[SearchHit], max_chars: int = 60) -> str:
    """比 `best_fact` 更严：只交出「念出去确实在回答问题」的句子，否则空串。

    为什么要有这一层：`best_fact` 挑的是「最像答案的那句」，用于喂给大模型当参考
    完全够用——模型会自己判断要不要用。但这条链路在 provider=mock / 上游降级时
    会**直接把这句话念出去**，那时没有任何东西替它把关。实测踩到的坑：
    问「酒店离湖边多远」，挑出来的是「某出租房离湖边若干英里」——
    那是另一个城市的民宿广告标题，念出去就是新的答非所问。

    所以直接播报另设门槛：必须带着度量（公里/米/分钟/小时/步行）和数字，
    句子要短，且不能是卖房文案。过不了就返回空串，让调用方闭嘴或走模板句——
    宁可不答，也不要念一句听起来像答案的噪声。
    """
    sentence = best_fact(query, hits, max_chars=max_chars)
    if not sentence:
        return ""
    if _AD_SMELL.search(sentence):
        return ""
    if _FOREIGN_UNIT.search(sentence):
        return ""
    if not re.search(r"(公里|千米|米|分钟|小时|步|车程)", sentence):
        return ""
    if not re.search(r"\d", sentence):
        return ""
    return sentence


class WebSearchClient:
    """按需检索，失败即静默降级。调用方不需要 try/except。"""

    def __init__(self, settings):
        self._settings = settings
        self._cache: dict[str, tuple[float, list[SearchHit]]] = {}

    # ---- 配置 ----
    def _provider(self) -> str:
        try:
            from .settings_store import effective

            return str(effective("websearch_provider", self._settings.websearch_provider) or "none").lower()
        except Exception:
            return str(getattr(self._settings, "websearch_provider", "none") or "none").lower()

    def _limit(self) -> int:
        try:
            from .settings_store import effective

            raw = effective("websearch_max_results", self._settings.websearch_max_results)
        except Exception:
            raw = getattr(self._settings, "websearch_max_results", 3)
        try:
            return max(1, min(5, int(raw)))
        except (TypeError, ValueError):
            return 3

    def enabled(self) -> bool:
        return (bool(getattr(self._settings, "danmaku_websearch", False))
                and self._provider() in {"json-api", "brave"}
                and bool(getattr(self._settings, "websearch_api_url", "").strip()))

    def limit(self) -> int:
        """每次检索最多取几条（对外公开，调度器注入 prompt 时按这个口径）。"""
        return self._limit()

    # ---- 主入口 ----
    async def search(self, query: str, limit: int | None = None) -> list[SearchHit]:
        q = build_query(query)
        if not q or not self.enabled():
            return []
        n = max(1, min(5, int(limit or self._limit())))

        key = f"{self._provider()}|{q}|{n}"
        now = time.time()
        cached = self._cache.get(key)
        if cached and now - cached[0] < _CACHE_TTL:
            return cached[1]

        try:
            hits = await asyncio.wait_for(self._fetch(q, n), timeout=_TIMEOUT + 1.0)
        except Exception as exc:  # 搜索永远不能拖累播报
            log.warning("检索服务未完成 (%s)", type(exc).__name__)
            hits = []

        if len(self._cache) >= _CACHE_MAX:
            self._cache.clear()
        self._cache[key] = (now, hits)
        return hits

    async def _fetch(self, query: str, limit: int) -> list[SearchHit]:
        mode = self._provider()
        endpoint = provider_url(self._settings.websearch_api_url)
        key = (self._settings.websearch_api_key or "").strip()
        if mode == "json-api":
            method = "POST"
            kwargs = {"headers":provider_auth(endpoint, key), "json":{"query":query, "limit":limit}}
        elif mode == "brave" and key:
            # Endpoint is operator-controlled; no implicit hosted account, quotas, or retries.
            method = "GET"
            kwargs = {"headers":{"X-Subscription-Token":key, "Accept":"application/json"},
                      "params":{"q":query, "count":limit}}
        else:
            return []
        async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False) as client:
            async with client.stream(method, endpoint, **kwargs) as r:
                r.raise_for_status()
                content = bytearray()
                async for part in r.aiter_bytes():
                    if len(content) + len(part) > 256 * 1024:
                        return []
                    content.extend(part)
                result = json.loads(content)
        if not isinstance(result, dict):
            return []
        obj = result.get("web") if mode == "brave" else result
        rows = obj.get("results") if isinstance(obj, dict) else None
        if not isinstance(rows, list):
            return []
        good = []
        for row in rows[:20]:
            if not isinstance(row, dict):
                continue
            title, snippet, url = row.get("title"), row.get("description" if mode == "brave" else "snippet"), row.get("url")
            if not all(isinstance(x,str) and x.strip() for x in (title,snippet,url)) or len(url)>2048:
                continue
            try:
                u = urlsplit(url)
                if u.scheme != "https" or not u.hostname or u.username or u.password:
                    continue
            except ValueError:
                continue
            title, snippet = _clean(title[:256]), _clean(snippet[:1200])
            if _relevant(query, title, snippet):
                good.append(SearchHit(title, snippet, url))
                if len(good)>=limit:
                    break
        return good
