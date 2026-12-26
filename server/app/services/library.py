"""话术库检索：把「弹幕问的问题」对到库里已有的那句上。

为什么需要它：弹幕没命中关键词脚本时，原来的做法是直接交给 LLM 现编。
但 .env 里 LLM_PROVIDER=mock 时，现编出来的只是模板句（把弹幕原文嵌进去），
听起来像「答了但没答到」。而库里其实已经有对应话术，只是没被检索到。

为什么不用向量库：这里就是内部小工具，检索对象是几十到几百条中文短句。
引 embedding 模型意味着多一个服务、多一份密钥、每次导入都要算一遍向量，
而收益在「多少钱 / 价格 / 贵不贵」这种同义改写上是有限的。
改成「领域概念词表 + 二元字组重叠」两层打分，零依赖、完全可解释：
命中的是哪条、哪个概念、多少分，接口里都能直接看到。

打分口径（0~1）：
  属性命中     0.85 * (答到的属性 / 问到的属性)   —— 主信号，管「问的是哪一面」
  概念命中     0.10 * (共有概念 / 弹幕侧概念数)   —— 佐证，管「是不是在聊同一件事」
  字组重叠     0.05 * overlap                    —— 次信号，管「这句就是那条的变体」
  整句包含     额外 +0.15                        —— 强信号，但要属性佐证
认不出属性时退回概念模式（0.85 概念 + 0.15 重叠），并且只有概念命中才给分；
认不出任何概念的弹幕（如「今天天气怎么样」）再退一层：只有字组重叠 >= 0.5 才给分。
只靠宽泛概念（location/scene/facility/welcome）沾边的一律压到 0.40，落在门槛之下。
低于 min_score 一律不返回——宁可不答，也不要答错。

两道硬闸门（在打分之前执行，命中即 0 分）：
  地点闸门  问题点名了某个专有地点（示例古街/观景点/示例建筑…），话术里必须真的在讲它
  属性闸门  问题问的是某个属性（人数/距离/价格/含不含/时间/下单/发货/许可），
            话术里必须真的含有该属性的答案要素

2026-12-05 现场事故：「房间最多能睡几个人」命中 id=22「258 里头是一晚房…」得 0.887。
原因是当时只有概念层——两条都在聊「房间」，于是话题相同即高分，
而「能睡几个人」这个真正的问题一个字都没被检查。属性闸门就是为这件事加的。
"""

from __future__ import annotations

import re

# 领域概念词表：一个概念下一串「弹幕会怎么说」和「话术里会怎么写」的常见词。
# 两边共用同一张表，所以「多少钱」能对上「价格都写在小黄车」。
_CONCEPTS: dict[str, tuple[str, ...]] = {
    "price": ("多少钱", "价格", "价钱", "售价", "贵", "便宜", "几块", "多少米", "实惠", "价格表"),
    "discount": ("优惠", "打折", "折扣", "活动", "福利", "券", "满减", "减价", "特价", "促销"),
    "order": ("下单", "购买", "拍下", "怎么买", "链接", "小黄车", "购物车", "下单流程", "拍一单"),
    "stock": ("库存", "现货", "有货", "断货", "补货", "还剩", "还有吗", "缺货"),
    "ship": ("发货", "快递", "物流", "多久到", "什么时候发", "包邮", "运费"),
    "follow": ("关注", "点赞", "粉丝", "加团", "灯牌", "关注一下"),
    "time": ("几点", "开播", "什么时候播", "下播", "直播时间", "每天几点"),
    "quality": ("质量", "材质", "面料", "成分", "好用吗", "质量怎么样", "耐不耐用"),
    "size": ("尺码", "尺寸", "大小", "码数", "身高体重", "偏大偏小"),
    "service": ("售后", "退换", "保修", "客服", "退货", "退款"),
    "welcome": ("新来的", "第一次来", "刚进来", "新人"),
    # ---------------------------------------------------------------- 场地类
    # 2026-12-05 加：直播间不只有带货的，还有酒店/民宿/景区/门店这类「场地」直播。
    # 原来的词表全是价格库存发货，观众问「酒店离湖边有多远」时一个概念都认不出，
    # 只能进保守模式（要求二元组重叠 ≥ 0.5），而库里那句「观景点离酒店不远，
    # 山顶视野开阔…」措辞与问题差得远，必然检索不到，最后落到大模型现编，
    # 于是出现「问了距离、答了山景」这种答非所问。
    # 注意：这里刻意不收「离」「湖」「山」这类单字。「离」在话术里到处都是
    # （「离店」「离不开」），单字命中会把任何带这个字的话术都算成「在讲位置」，
    # 直接造成答非所问。词表一律用双字以上、语义明确的说法。
    "location": ("多远", "距离", "离这儿", "离酒店", "离景区", "怎么走", "在哪", "位置",
                 "地址", "开车", "停车", "交通", "附近", "周边", "步行", "几分钟",
                 "车程", "地铁", "打车", "怎么去"),
    "scene": ("湖边", "湖景", "山上", "山景", "景区", "景点", "风景", "视野", "环境",
              "安静", "热闹", "好玩", "逛逛", "老街", "小吃", "夜景", "拍照", "打卡"),
    "facility": ("设施", "配套", "咖啡厅", "咖啡", "棋牌室", "麻将", "会议室", "开会", "团建",
                 "亲子", "小孩", "孩子", "洗衣", "洗衣机", "酒吧", "泳池", "健身房", "停车位"),
    "room": ("房型", "房间", "标间", "大床", "双床", "几间", "几室", "入住", "退房",
             "押金", "早餐", "空调", "热水", "独卫", "卫生间"),
    # 「能睡几个人 / 住得下几个」是房型直播里最高频的问题之一，但它问的是容量，
    # 不是房型也不是价格。原来词表里没有容量概念，「能睡几个人」只能靠「房间」
    # 两个字落到 room 上，于是任何提到房间的话术都成了候选。
    # 这里只收明确的容量说法，刻意不收「双人」「四人」这类裸词——带货话术里的
    # 「双人份套餐」「四人餐」会把容量概念误点亮。
    "capacity": ("能睡", "可住", "住得下", "睡得下", "容纳", "加床", "床位", "几人间",
                 "双人房", "三人间", "亲子房", "家庭房", "大床房", "标间房"),
}

# Instance-specific names are provided voluntarily by the operator; no customer vocabulary ships here.
from ..core.config import get_settings as _settings

def _local_names():
    raw = _settings().local_place_names
    return tuple(dict.fromkeys(p.strip() for p in raw.split(",") if 2 <= len(p.strip()) <= 32))[:128]

_SPECIFIC_PLACES: tuple[str, ...] = _local_names() + ("高铁站",)
_PLACES: tuple[str, ...] = _SPECIFIC_PLACES + ("酒店", "民宿", "客栈", "景区", "湖边", "老街", "前台", "大堂")

# 这些概念太宽（「附近」「停车」「环境」在几十条话术里都出现），
# 只靠它们命中不足以证明这条话术回答了问题，打分要压到门槛以下。
# room 也算：id=7 那条讲示例古街的话术里有「比窝在房间刷手机强」，
# 于是「房间大不大」「有热水吗」都能靠 room 概念拿到 0.85——同样是答非所问。
_WEAK_CONCEPTS: set[str] = {"location", "scene", "welcome", "facility", "room"}

# ---------------------------------------------------------------- 具体事物（entity）
# 属性答到了，对象还可能错。「门票多少钱」问的是门票，「押金多少」问的是押金，
# 而库里只有「双床房贵30块」——价格属性对得上，东西不是那个东西。
# 所以再加一层：问题里点名的具体事物，话术里必须真的在讲。
# 与概念的区别：概念是「在聊哪一类」（room 覆盖房间/床/早餐/押金一大片），
# 实体是「问的到底是哪一样」。泛泛的话题匹配永远会错，只有实体对上了才算答到。
_ENTITIES: tuple[str, ...] = (
    "早餐", "早饭", "午餐", "晚饭", "宵夜", "押金", "发票", "门票", "热水", "空调",
    "停车", "车位", "咖啡厅", "咖啡", "棋牌室", "棋牌", "麻将", "泳池", "健身房",
    "洗衣", "wifi", "WiFi", "网络", "床单", "毛巾", "拖鞋", "洗漱", "隔音", "打扫",
    "宠物", "加床", "亲子", "儿童", "电梯", "行李", "身份证", "二维码",
    # 退改预约是直播里问得最多的一类，而且答案就写在 id=23/id=24 两条流程话术里。
    # 少了这几个词，「可以退吗」「怎么预约」会因为概念和属性都认不出而直接落空，
    # 明明库里有答案却说「我记下来问清楚」——这种漏检和答错一样伤。
    "退款", "退改", "改期", "预约", "取消", "核销",
)

# 每个实体的说法变体。观众问的是「能退吗」「怎么约」，话术里写的是「退款」「预约」，
# 逐字比对必然落空。第一项是标准名（也是概念表里用的写法）。
_ENTITY_VARIANTS: dict[str, tuple[str, ...]] = {
    "早餐": ("早餐", "早饭", "早点"),
    "午餐": ("午餐", "午饭", "中饭"),
    "晚饭": ("晚饭", "晚餐"),
    "押金": ("押金",),
    "发票": ("发票", "开票"),
    "门票": ("门票", "景点票", "景区票"),
    "热水": ("热水",),
    "空调": ("空调",),
    "停车": ("停车", "车位", "车库"),
    "咖啡": ("咖啡厅", "咖啡"),
    "棋牌": ("棋牌室", "棋牌", "麻将", "打牌"),
    "泳池": ("泳池", "游泳池"),
    "洗衣": ("洗衣", "洗衣服"),
    "网络": ("wifi", "WiFi", "网络", "网速"),
    "洗漱": ("洗漱", "拖鞋", "毛巾", "床单"),
    "宠物": ("宠物", "猫", "狗"),
    "加床": ("加床", "床位", "加个床"),
    "亲子": ("亲子", "儿童", "小孩", "孩子"),
    "退改": ("退款", "退吗", "能退", "退钱", "退改", "改期", "改日子", "取消"),
    "预约": ("预约", "怎么约", "约一下", "订房", "订日子"),
    "核销": ("核销", "扫码", "二维码"),
}

# ---------------------------------------------------------------- 问题焦点（facet）
# 光有话题域不够。实测事故：「房间最多能睡几个人」命中 id=22
# 「258 里头是一晚房，加两个人早中晚三顿。不含的是来回路费…」，
# 得分 0.887（远超 0.45 门槛），播出去就是答非所问——
# 那条话术在讲价格和餐食，一个字都没回答「能睡几个人」。
# 概念表只回答「是不是在聊房间」，回答不了「问的是房间的哪一面」。
#
# 所以再加一层：先从弹幕里认出「问的是哪个属性」（_FACET_ASK），
# 再要求候选话术里真的含有该属性的答案要素（_FACET_PROOF）。
# 属性对不上就否决（返回 0），宁可不答、走库外诚实兜底，也不要播一句错的。
# 认不出属性时完全不干预，保持原有打分行为。
_FACET_ASK: dict[str, re.Pattern[str]] = {
    "headcount": re.compile(
        r"(几|多少)\s*(个|位)?\s*人|能睡|睡(几|多少)|住(几|多少)个|几人间"
        r"|加床|床位|住得下|睡得下|能住"
    ),
    "distance": re.compile(
        r"多远|距离|怎么走|怎么去|开车|车程|步行|几公里|多少公里|几分钟|离.{0,8}(远|近)"
    ),
    "price": re.compile(
        r"多少钱|价格|价钱|几块|多少米|贵不贵|贵吗|收费|要钱|免费吗|什么价"
    ),
    "included": re.compile(r"包含|包括|含不含|包不包|有没有含|赠送|包吃|包住|含吗"),
    "opening_date": re.compile(
        r"什么时候开[业张]|哪年开[业张]|哪天开[业张]|几号开[业张]|何时开[业张]"
        r"|开[业张](?:时间|日期|多久|几年|的|是)|哪一年开[业张]|几几年开[业张]|开了多久|(?:哪年|哪一年|几几年|什么时候)(?:开始营业|开的)"
    ),
    "renovation_date": re.compile(
        r"什么时候(?:重新)?(?:装[修潢]|翻新|翻修)|哪年(?:重新)?(?:装[修潢]|翻新|翻修)"
        r"|(?:装[修潢]|翻新|翻修)(?:时间|日期|多久|几年|过吗|过没)|几几年(?:装[修潢]|翻新|翻修)"
    ),
    "schedule": re.compile(r"几点|什么时候|多久|多长时间|几天|几号|哪天"),
    "order": re.compile(r"怎么下单|怎么买|在哪买|怎么拍|下单|购买|链接|小黄车|购物车|怎么订|订房"),
    "ship": re.compile(r"发货|快递|物流|包邮|运费|什么时候到|几天到"),
    # 「能不能带宠物 / 可不可以加床」这类问的是许可，不是能力也不是价格。
    # 原来没有这一面，只能落到保守模式靠字组重叠，实测「能带宠物吗」对 id=25
    # 只有 0.375，差一点门槛，答案就在库里却检索不到。
    "permission": re.compile(r"能带|可以带|能不能|可不可以|可以吗|行不行|允许|让不让|禁止|能加|能换|能改"),
    # 退改预约这类问的是「怎么办」，跟价格、时间都不是一回事。
    # 原来没有这一面，「怎么预约」只能靠「预约」两个字去撞，
    # 结果撞上了加价话术里那句「以你预约时候确认的为准」——提到了预约，但没讲怎么约。
    "process": re.compile(r"怎么预约|怎么约|预约流程|怎么改|怎么退|能退吗|可以退吗|退款|改期|取消"),
}

# 每个属性「答到了」的证据。要求话术里至少出现一个，否则视为没回答这个问题。
_FACET_PROOF: dict[str, re.Pattern[str]] = {
    "headcount": re.compile(
        # 明确的容量说法：可住 4 人 / 能住 6 位 / 容纳 10 人
        r"(可住|能住|住得下|睡得下|容纳|可以住)\s*[\d一二两三四五六七八九十]+"
        # N 人间 / N 人房
        r"|[\d一二两三四五六七八九十]+\s*人(间|房)"
        # 套餐配几人：按两个人配 / 两个人的量 / 双人份
        r"|按\s*[两二三四五六七八九十\d]+\s*个?人"
        r"|[两二三四五六七八九十\d]+\s*个人(的|份|量|配)"
        # 人数规则：就是四个人，得拍两份
        r"|(就是|一共|总共|最多)\s*[两二三四五六七八九十\d]+\s*个?人"
    ),
    "distance": re.compile(
        # 「35平，床1米8」里的「1米」不是距离，米后紧跟数字的一律不算
        r"\d+\s*(公里|千米|km|KM)|\d+\s*米(?!\s*\d)"
        r"|(步行|开车|车程|打车|地铁|走过去|走路|高铁)\s*.{0,8}(分钟|米|公里|小时)"
        r"|离.{0,10}(不远|很近|几分钟|多少|两个来小时)"
        r"|(不远|很近)"
    ),
    "price": re.compile(
        r"(?:\d+|[零一二两三四五六七八九十百千万]+)\s*(元|块|米)"
        r"|(价格|售价|价钱|活动价|原价|现价|单价|收费|免费|¥\s*\d+)"
        r"|\d{2,}\s*(里头|起|左右|上下|一晚|一晚房|一位|一份)"
    ),
    "included": re.compile(r"(包含|包括|含|赠送|免费|不含|不包|另收|另算|另加)"),
    # 开业时间与装修时间严格分离：地址、交通、营业时间及装修年份都不得冒充开业日期。
    "opening_date": re.compile(
        r"(?:(?:19|20)\d{2}\s*年(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?)?\s*(?:酒店|本店|本酒店)?\s*(?:正式|全新|对外)?开[业张]"
        r"|(?:正式|全新|对外)?开[业张](?:时间|日期)?(?:是|于|在|为)?\s*(?:19|20)\d{2}\s*年(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?)?"
        r"|(?:一九|二[零〇])[〇零一二三四五六七八九]{2}年(?:正式|全新|对外)?开[业张]|新?开[业张]\s*(?:已经?|已有|快|了|近)?\s*[\d一二两三四五六七八九十半]+\s*(?:多)?年)"
    ),
    "renovation_date": re.compile(
        r"(?:(?:19|20)\d{2}\s*年(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?)?\s*(?:酒店|本店|本酒店)?\s*(?:重新|全部|整体)?(?:装[修潢]|翻新|翻修)"
        r"|(?:重新|全部|整体)?(?:装[修潢]|翻新|翻修)(?:时间|日期)?(?:是|于|在|为)?\s*(?:19|20)\d{2}\s*年(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?)?"
        r"|(?:装[修潢]|翻新|翻修)\s*(?:已经?|已有|了|近)?\s*[\d一二两三四五六七八九十半]+\s*(?:多)?年)"
    ),
    "schedule": re.compile(r"\d+\s*(点|分钟|小时|天)|(上午|下午|晚上|中午|早上|开播|结束)"),
    "order": re.compile(r"(下单|购买|拍下|拍一单|小黄车|购物车|链接|下单流程)"),
    "ship": re.compile(r"(发货|快递|物流|包邮|运费|顺丰|当天发|次日发)"),
    # 许可类：话术里得有明确的「能/可以/不行/不能」判断，光提一嘴「宠物」不算回答
    "permission": re.compile(
        r"(能带|可以带|能加|可以加|能换|可以换|能改|可以改|能用|允许|不让|不行|不可以|不能|不得|没问题|可以的|能，|可以，)"
    ),
    # 流程类：话术里得真的在讲步骤/条件，而不是顺口提一句「预约」
    "process": re.compile(
        r"(拍下券|点预约|选住的日子|后台确认|三步|按平台规则|申请退款|自动核销|"
        r"看当天房态|早点跟酒店说|日子没想好|先别约|放着)"
    ),
}

# 严格事实字段：提问命中这些字段时，候选答案必须有明确证据，不得拿相近话题/地址/营销稿顶替。
_STRICT_FACT_FACETS = {"opening_date", "renovation_date"}

# 适用条件词组：问题指名了某条件（周末/节假日/平日/双床/大床）时，
# 候选答案如果明确只限定了互斥条件，判定为不适用。
_CONDITION_GROUPS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("周末", "周六", "周日", "星期六", "星期天"), ("周中", "平日", "工作日")),
    (("周中", "平日", "工作日"), ("周末", "周六", "周日", "星期六", "星期天")),
    (("节假日", "法定节假日", "国庆", "五一", "元旦", "春节"), ("平日", "工作日")),
    (("双床", "标间"), ("大床",)),
    (("大床",), ("双床", "标间")),
)

# 含价格/日期/适用条件的短句：裁剪短答案时不得删掉这些信息。
_CRITICAL_CLAUSE_RE = re.compile(
    r"(?:\d+\s*(?:元|块|米|折|%|晚|天|位|人)|¥\s*\d+|￥\s*\d+"
    r"|(?:19|20)\d{2}\s*年|\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?"
    r"|周末|周中|平日|工作日|节假日|有效期|截止|有效|激活"
    r"|补差|加价|另收|另算|不含|不在|不退|不可|不能|不得|仅限|限用|须|需提前|预约|满\d|起"
    r"|除了|除.{0,8}外|套餐价|一分不加|均按|都按|按.{0,8}价"
    r"|以.{0,12}为准|权益|个别|单独|另行|规则|实名|借|转让|核验|二选一|差价)"
)

_SENTENCE_SPLIT_RE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?")

_PUNCT = re.compile(r"[\s，,。.！!？?；;：:、\"'“”‘’（）()\[\]【】<>《》/\\|~～\-—_*#]+")


def _bigrams(text: str) -> set[str]:
    """二元字组。中文没有空格，二元组是最省事又够用的近似 n-gram。"""
    s = _PUNCT.sub("", text or "")
    if len(s) < 2:
        return {s} if s else set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


def concepts(text: str) -> set[str]:
    """文本里出现了哪些领域概念。"""
    t = text or ""
    return {name for name, words in _CONCEPTS.items() if any(w in t for w in words)}


def facets(text: str) -> set[str]:
    """弹幕问的是哪几个属性（人数/距离/价格/含不含/时间/下单/发货）。

    与 concepts 的区别：concepts 判「在聊哪个话题」，facets 判「问这个话题的哪一面」。
    「房间最多能睡几个人」与「258 一晚房含三餐」同属 room 话题，
    但前者问 capacity、后者答 price，这就是要拦下来的错配。
    """
    t = text or ""
    return {name for name, pat in _FACET_ASK.items() if pat.search(t)}


def _answers_facet(facet: str, script_text: str) -> bool:
    """话术里是否真的含有该属性的答案要素。"""
    pat = _FACET_PROOF.get(facet)
    if pat is None:
        return True
    if facet in _STRICT_FACT_FACETS:
        # Dates must belong to the same clause as the fact. A plan, a neighbouring
        # hotel or a negated year is not evidence, even if its digits look right.
        if re.search(r"未核实|待核|不确定|不详|未知|没(?:有)?记录|(?:尚未|未|还在)(?:确认|确定|核对|核实)|听说|据说|隔壁|别家|另一家", script_text):
            return False
        for clause in re.split(r"[，,。；;！？!?、\n]", script_text.replace("：", "").replace(":", "")):
            if re.search(r"没(?:有)?|并非|不是|不是在|尚未|未曾|计划|预计|拟于|预期|如果|据传|可能", clause):
                continue
            if pat.search(clause):
                return True
        return False
    return bool(pat.search(script_text or ""))


# 属性证据必须和实体挨着，才算「答的是这件事的这件事」。
# 反例：「门票多少钱」对 id=22「258 里头是一晚房…不含的是来回路费、景区门票」——
# 门票确实提到了，价格也确实有（258），但那 258 说的是房费，
# 门票在句子里是「不含」的对象，一个价都没报。
# 只有把「价格证据」限制在实体前后 20 字内，才能逼出「50 块清洁费」这种真答案。
_NEAR_WINDOW = 20
_NEEDS_ADJACENCY = {"price"}


def _facet_near_entity(facet: str, entity_names: set[str], script_text: str) -> bool:
    """该属性的证据是否出现在问题实体附近。"""
    pat = _FACET_PROOF.get(facet)
    if pat is None:
        return False
    t = script_text or ""
    for name in entity_names:
        for word in _ENTITY_VARIANTS.get(name, (name,)):
            for m in re.finditer(re.escape(word), t):
                lo = max(0, m.start() - _NEAR_WINDOW)
                hi = min(len(t), m.end() + _NEAR_WINDOW)
                if pat.search(t[lo:hi]):
                    return True
    return False


def places(text: str) -> set[str]:
    """文本里提到了哪些地点。"""
    t = text or ""
    return {p for p in _PLACES if p in t}


def _specific_places(text: str) -> set[str]:
    """只取专有地点名词，泛称（酒店/景区/湖边）不算。"""
    t = text or ""
    return {p for p in _SPECIFIC_PLACES if p in t}


def entities(text: str) -> set[str]:
    """文本里提到了哪些具体事物（早餐/押金/门票/停车…）。

    观众不会照着话术里的词问。问「可以退吗」的时候不会说「退款」，
    问「怎么约」的时候不会说「预约」。所以每个实体带一组变体，
    命中任一变体都算问到、答到了这件事。
    """
    t = (text or "").lower()
    got = set()
    for name, words in _ENTITY_VARIANTS.items():
        if any(w.lower() in t for w in words):
            got.add(name)
    return got


def score(danmaku: str, script_text: str) -> tuple[float, list[str]]:
    """返回 (0~1 得分, 命中的概念)。"""
    q = (danmaku or "").strip()
    t = (script_text or "").strip()
    if not q or not t:
        return 0.0, []
    qc, tc = concepts(q), concepts(t)
    qb, tb = _bigrams(q), _bigrams(t)
    overlap = len(qb & tb) / len(qb) if qb else 0.0
    common = qc & tc

    # 地点闸门：问题点名了某个地方（示例古街/观景点/示例建筑…），
    # 那候选话术里就必须真的在讲那个地方。
    # 否则「示例古街怎么去」会因为「开车两个来小时」被距离证据点亮，
    # 答成「从出发地开车过来两个来小时」——问的是去景点的路，答的是来酒店的路。
    qp = _specific_places(q)
    place_hit = qp & places(t) if qp else set()
    if qp and not place_hit:
        return 0.0, []
    # 地点就摆在话术开头（「示例古街，本地人叫…」「观景点离酒店不远」）：
    # 这条就是专为讲这个地方写的，比只在行程里顺带提一句的那些更像正解。
    place_lead = bool(place_hit) and any(p in t[:12] for p in place_hit)

    # 实体闸门：问题点名的东西，话术里必须也在讲。
    # 「押金多少」和「双床房贵 30 块」同属 price 属性，但押金和房价是两码事；
    # 「有咖啡厅吗」和「房间多大」同属 facility，咖啡厅和房间也是两码事。
    # 属性只能保证「答的是同一类问题」，实体才保证「答的是同一件事」。
    qe = entities(q)
    entity_hit = qe & entities(t)
    if qe and not entity_hit:
        return 0.0, []

    # 属性闸门：问的是「能睡几个人」，话术里却没有任何容量表达 → 否决。
    # 这一步必须排在概念打分之前：概念分高达 0.887 的错配正是事故现场。
    asked = facets(q)
    strict_asked = asked & _STRICT_FACT_FACETS
    if strict_asked:
        # 严格事实字段（如开业日期、装修日期）：必须命中对应字段证据，
        # 不得退化到通用 schedule 或字组重叠，更不得混淆开业与装修或拿地址顶替。
        if not all(_answers_facet(f, t) for f in strict_asked):
            return 0.0, []
    if asked:
        answered = {f for f in asked if _answers_facet(f, t)}
        if strict_asked:
            # 问开业/装修时，只要严格字段本身已答到，就不让附带的泛 schedule 冲淡分数
            answered |= (asked & {"schedule"})
        # 价格、时间这类数字属性必须挨着实体才算数（见 _facet_near_entity 的注释）。
        for f in list(answered & _NEEDS_ADJACENCY):
            if qe and not _facet_near_entity(f, entity_hit or qe, t):
                answered.discard(f)
        # 问的是「怎么去某个地方」，话术里虽没有距离数字，但整条就是在讲那个地方
        # 怎么玩怎么走（「住这边晚饭后散步过去」）——这类也算答到了，只是分数稍低。
        if not answered and place_lead and "distance" in asked:
            answered = {"distance"}
        if answered:
            # 属性答到了，这是比「同属一个话题」精确得多的信号，直接给高分底子；
            # 概念重叠退化成「是不是在聊同一件事」的佐证，只占 0.10。
            topic = (len(common) / len(qc)) if qc else 0.0
            s = 0.85 * (len(answered) / len(asked)) + 0.10 * topic + 0.05 * overlap
            if len(q) >= 3 and q in t:
                s += 0.15
            if place_lead and not _answers_facet("distance", t):
                # 靠「整条在讲这个地方」补上来的距离分，不给满，压在纯属性命中之下
                s = min(s, 0.80)
            return round(min(1.0, s), 4), sorted(common or answered)
        # 一个属性都没答到。除非这句基本就是问题的逐字复述（观众把话术原样打出来），
        # 否则一律不认。
        if len(qb) >= 3 and overlap >= 0.8:
            return round(min(1.0, 0.45 * overlap + 0.15), 4), sorted(common)
        return 0.0, []

    if not qc:
        # 实体对上了就是答到了，不必再要求字组重叠够高。
        # 「可以退吗」和「可以在抖音按平台规则申请退款」共享的字组只有「可以」，
        # 重叠率 33% 够不上 50% 的变体门槛，可它就是这句话的答案。
        # 「怎么预约」对 id=23 同理。实体闸门已经在前面把关，
        # 走到这里说明问题点名的那件事，这条话术里确实在讲。
        if entity_hit:
            return round(min(1.0, 0.70 + 0.15 * overlap), 4), sorted(entity_hit)
        # 认不出概念：只认「这句基本就是那条的变体」，门槛放高。
        # 另外要求弹幕本身够长——两个字的「来了」只有一个字组，
        # 只要话术里含「来了」就 100% 重叠，会把无关的段落认成答案。
        if len(qb) < 3:
            return 0.0, []
        if overlap >= 0.5:
            return round(min(1.0, 0.45 * overlap + (0.15 if q in t else 0.0)), 4), []
        return 0.0, []

    if not common:
        return 0.0, []
    base = 0.85 * (len(common) / len(qc))
    s = base + 0.15 * overlap
    if len(q) >= 3 and q in t:
        s += 0.15
    # 只有「话题沾边」没有属性佐证时压分。
    # 「停车方便吗」靠 location 概念（词表里有「停车」）就能拿 0.85，
    # 但库里 30 条话术一条停车内容都没有，播出去的是地址和观景点——
    # 这正是「答了但没答到」的原型。这类宁可落空，让库外兜底说「我记下来问清楚」。
    # 带属性的问题（「离湖边多远」有 distance）不走这条路，不受影响。
    # 实体对上了也不压：「有咖啡厅吗」的 facility 概念确实宽，
    # 但 id=5 里明明白白写着「咖啡厅」，这条就是答案，压掉它等于把对的也扔了。
    if common <= _WEAK_CONCEPTS and not entity_hit:
        s = min(s, 0.40)
    if entity_hit:
        s = max(s, 0.60)
    return round(min(1.0, s), 4), sorted(common)


def search(
    danmaku: str,
    scripts: list,
    min_score: float = 0.45,
    limit: int = 1,
    spoken_only: bool = True,
) -> list[tuple[object, float, list[str]]]:
    """在 scripts（需有 .text 属性）里找最匹配的几条，按分数降序。

    spoken_only=True 时先过一道「这行像不像能念的话术」：
    库里可能有历史导入留下的说明/提纲（本轮导入侧已修，但旧数据不会自己消失），
    检索到它们会把「尚缺、未编造的信息：…」这种句子直接播出去。
    """
    if spoken_only:
        # 惰性导入：classify 不依赖 library，放顶层也不会循环，但检索是热路径，
        # 只在真的需要时再拉进来
        from .classify import classify_line

        scripts = [sc for sc in (scripts or []) if classify_line(getattr(sc, "text", "") or "").keep]

    scored: list[tuple[object, float, list[str]]] = []
    for sc in scripts or []:
        s, hits = score(danmaku, getattr(sc, "text", "") or "")
        if s >= min_score:
            scored.append((sc, s, hits))
    # 只按分数排序（Python 排序稳定）：同分时保持传入顺序，
    # 调用方把「关键词脚本」放在池子最前面，于是同分优先选那条专为问题写好的话术，
    # 而不是随手一条也提到了同个概念的欢迎语。优先级不再参与排序——
    # 它会在同分时把顺序打乱，行为变得依赖 priority 大小而不依赖匹配程度。
    scored.sort(key=lambda x: -x[1])
    return scored[:limit]


def _condition_conflict(question: str, script_text: str) -> str:
    """检查问题中的适用条件与候选答案是否互斥（例如周末 vs 仅周中、双床 vs 大床）。"""
    q = question or ""
    t = script_text or ""
    for ask_terms, opp_terms in _CONDITION_GROUPS:
        if any(w in q for w in ask_terms):
            has_same = any(w in t for w in ask_terms)
            has_opp = any(w in t for w in opp_terms)
            if has_opp and not has_same:
                return "condition_mismatch"
    return ""


def is_answer_applicable(
    question: str,
    script_text: str,
    *,
    keywords: list[str] | None = None,
    is_faq: bool = True,
    is_product_card: bool = False,
) -> tuple[bool, str]:
    """统一答案适用性检查：关键词命中与相似召回都必须经过这道闸门。

    检查维度：
    - 文本可播性（拦截内部说明/提纲）
    - 地点/产品一致性
    - 实体一致性（如押金、门票、停车、早餐）
    - 严格事实字段与问题意图一致性（开业日期 ≠ 装修日期 ≠ 地址/交通）
    - 适用条件一致性（周末/平日/节假日/房型等不得互斥）
    - 主循环营销稿限制：非 FAQ 主稿不得因相似度直接拿长段介绍作答
    """
    q = (question or "").strip()
    t = (script_text or "").strip()
    if not q or not t:
        return False, "empty"

    from .classify import classify_line
    from .sentence_split import split_sentences

    # 主循环营销稿仍过可播性检查；已审核 FAQ 允许含冒号/破折号等说明格式。
    if not is_faq:
        if not classify_line(t).keep:
            return False, "not_spoken_script"
        # 主循环营销稿防误播：长段多句介绍不得仅凭相似度当 FAQ 答案直接播出去。
        if len(t) > 60 or len(split_sentences(t)) > 2:
            return False, "main_script_too_long"

    qp = _specific_places(q)
    if qp and not (qp & places(t)):
        return False, "place_mismatch"

    # 严格事实字段（开业日期 / 装修日期）对所有来源（含关键词、商品卡、模板）一律硬校验。
    asked = facets(q)
    strict_asked = asked & _STRICT_FACT_FACETS
    if strict_asked:
        for f in strict_asked:
            if not _answers_facet(f, t):
                return False, f"missing_{f}"
        # 问开业日期但答案只有装修日期，或反之，均判不适用
        if "opening_date" in strict_asked and _answers_facet("renovation_date", t) and not _answers_facet("opening_date", t):
            return False, "opening_renovation_confused"
        if "renovation_date" in strict_asked and _answers_facet("opening_date", t) and not _answers_facet("renovation_date", t):
            return False, "opening_renovation_confused"

    # 含 {danmaku} 的历史占位模板不按字面做一般属性校验（严格事实字段已在上方拦掉）。
    is_template = "{danmaku}" in t

    # 商品卡已通过 exact product + normalized keyword 校验，仅检查冲突与严格事实字段。
    if is_product_card:
        if conflict := _condition_conflict(q, t):
            return False, conflict
        return True, "ok"

    if not is_template:
        if conflict := _condition_conflict(q, t):
            return False, conflict

        qe = entities(q)
        entity_hit = qe & entities(t)
        if qe and not entity_hit:
            return False, "entity_mismatch"

        if asked and not strict_asked:
            answered = {f for f in asked if _answers_facet(f, t)}
            for f in list(answered & _NEEDS_ADJACENCY):
                if qe and not _facet_near_entity(f, entity_hit or qe, t):
                    answered.discard(f)
            if not answered:
                # 兜底：若只是整句口语提问「怎么办/怎么用」且无严格字段，仅允许明确匹配关键词的 FAQ
                # （如关键词「优惠码」配「这里是具体的活动规则」），不放过价格/人数/时间/距离/许可等硬事实。
                hard_facets = asked & {"headcount", "distance", "price", "included", "schedule", "permission"}
                if hard_facets or not is_faq:
                    return False, "facet_mismatch"
                if not any(k and not k.startswith("商品=") and k in q for k in (keywords or [])):
                    return False, "facet_mismatch"

    return True, "ok"


def select_short_answer(text: str, *, target_max: int = 60) -> str:
    """优先保留 30~60 字简短答案；若精简会删掉价格限制、日期或适用条件，则保留全文。"""
    t = (text or "").strip()
    if len(t) <= target_max:
        return t
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.findall(t) if s.strip()]
    if len(sentences) <= 1:
        return t
    kept: list[str] = []
    dropped: list[str] = []
    total = 0
    for s in sentences:
        if total + len(s) <= target_max or not kept:
            kept.append(s)
            total += len(s)
        else:
            dropped.append(s)
    if not dropped:
        return t
    # 不得为压字数删掉任何含价格、日期、适用条件或限制的句子。
    # A missing keyword never proves that a clause is dispensable. Only drop
    # familiar, non-factual pleasantries; leave every unclassified clause intact.
    tail_only = re.compile(r"(?:谢谢(?:大家|关注|支持)?|感谢(?:大家|各位)?(?:的)?(?:关注|支持|喜爱)|欢迎(?:大家|各位朋友)?(?:来玩|关注)|希望(?:能)?帮到您)[。！!，, ]*")
    if any(_CRITICAL_CLAUSE_RE.search(s) or not tail_only.fullmatch(s) for s in dropped):
        return t
    return "".join(kept).strip()


__all__ = [
    "score",
    "search",
    "concepts",
    "facets",
    "entities",
    "places",
    "is_answer_applicable",
    "select_short_answer",
    "_bigrams",
]
