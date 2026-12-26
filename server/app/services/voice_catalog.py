"""Factory voices advertised by model/region; never infer provider IDs from display names.

Source: https://help.aliyun.com/zh/model-studio/qwen-audio-tts-voice-list
The four shared voices are listed for Plus and Flash. The curated Mandarin voices
are Beijing Flash only. These are documented candidates, not an entitlement probe.
"""
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import settings_store

PLUS = "qwen-audio-3.1-tts-plus"
FLASH = "qwen-audio-3.1-tts-flash"
LEGACY_DEFAULT = "longanqian_v3.1"


@dataclass(frozen=True)
class Preset:
    pid: str
    name: str
    group: str
    model: str
    category: str = "classic"

    @property
    def label(self):
        return f"{self.name} · Flash" if self.model == FLASH else self.name


EDGE = (
    Preset("zh-CN-YunxiNeural", "云希·男声活泼", "微软神经语音", "azure"),
    Preset("zh-CN-YunjianNeural", "云健·男声激情", "微软神经语音", "azure", "premium"),
    Preset("zh-CN-XiaoxiaoNeural", "晓晓·女声温暖", "微软神经语音", "azure"),
)

SHARED = (
    ("longanlingxin", "龙安灵心·女声", "多语种"),
    ("xunanchuan", "许南川·男声", "多语种"),
    ("longanhuan", "龙安欢·女声", "多语种"),
    ("longanfengyue", "龙安风悦·女声", "多语种"),
)

BEIJING_MANDARIN = (
    ("yuxiaoyun", "于小云·元气女声", "活力带货"),
    ("xiaxiaochen", "夏小晨·明亮女声", "活力带货"),
    ("anmingyuan", "安明远·清亮男声", "活力带货"),
    ("longshao", "龙邵·活力男声", "活力带货"),
    ("xuxiaoqiao", "徐小俏·俏皮女声", "活力带货"),
    ("yunhuanhuan", "云欢欢·热情女声", "活力带货"),
    ("longlaotie", "龙老铁·东北男声", "活力带货"),
    ("wenhuaiqing", "温怀清·柔和女声", "亲切接待"),
    ("anxiaolan", "安小岚·清甜女声", "亲切接待"),
    ("xieshurou", "谢舒柔·知性女声", "亲切接待"),
    ("yeqinghe", "叶清禾·温柔女声", "亲切接待"),
    ("longze", "龙泽·暖调男声", "亲切接待"),
    ("longcheng", "龙橙·磁性男声", "亲切接待"),
    ("longyan", "龙颜·亲切女声", "亲切接待"),
    ("guyunshu", "顾云舒·电台女声", "故事讲解"),
    ("baianran", "白安然·低沉女声", "故事讲解"),
    ("longjin", "龙津·温润男声", "故事讲解"),
    ("longnan", "龙楠·叙事男声", "故事讲解"),
    ("longxiaocheng", "龙小诚·低音男声", "故事讲解"),
    ("huozhuoshi", "霍拙石·透亮男声", "故事讲解"),
    ("xuyuyuan", "许玉远·成熟女声", "清晰播报"),
    ("longjing", "龙婧·沉稳女声", "清晰播报"),
    ("longshu", "龙书·沉稳男声", "清晰播报"),
    ("longshuo", "龙硕·干练男声", "清晰播报"),
    ("longtian", "龙天·理性男声", "清晰播报"),
)
SHARED_IDS = {v + "_v3.1" for v, _, _ in SHARED}
FLASH_ONLY_IDS = {v + "_v3.1" for v, _, _ in BEIJING_MANDARIN}


def is_beijing(base_url: str) -> bool:
    u = urlsplit((base_url or "").strip())
    host = (u.hostname or "").lower()
    return u.scheme == "https" and (host == "dashscope.aliyuncs.com" or host.endswith(".cn-beijing.maas.aliyuncs.com"))


def is_private_voice(pid: str) -> bool:
    return pid.startswith(("qwen-audio-", "cosyvoice-", "clone-"))


def compatible_clone(s, pid: str) -> bool:
    # Mock deployments exercise existing cloning views without upstream audio.
    return s.tts_provider.lower() == "mock" or (
        s.tts_provider.lower() == "qwen" and pid.startswith(s.tts_model + "-")
    )


def instance_default(s) -> str:
    voice = settings_store.effective("tts_voice", s.tts_voice)
    if s.tts_provider.lower() != "qwen":
        return voice
    def public(value):
        return value and not is_private_voice(value) and (
            value not in FLASH_ONLY_IDS or (s.tts_model in (PLUS, FLASH) and is_beijing(s.tts_base_url))
        )
    if public(voice):
        return voice
    if public(s.tts_voice):
        return s.tts_voice
    # Older versions could persist a private clone as an instance-wide voice.
    return "longanhuan_v3.1" if s.tts_model in (PLUS, FLASH) else ""


def options(s) -> tuple[Preset, ...]:
    provider, model = s.tts_provider.lower(), s.tts_model.strip()
    if provider in {"azure", "mock"}:
        return EDGE
    out = []
    configured = (s.tts_voice or "").strip()
    if configured and not is_private_voice(configured) and configured not in SHARED_IDS | FLASH_ONLY_IDS:
        name = "龙安倩·女声（原配置）" if configured == LEGACY_DEFAULT else "服务端原配置音色"
        out.append(Preset(configured, name, "原配置", model))
    if provider == "qwen" and model in (PLUS, FLASH):
        out.extend(Preset(v + "_v3.1", n, g, model) for v, n, g in SHARED)
        if is_beijing(s.tts_base_url or ""):
            out.extend(Preset(v + "_v3.1", n, g, FLASH, "premium") for v, n, g in BEIJING_MANDARIN)
    # Existing Android versions use the first ready voice as a new task's default.
    return tuple(sorted(out, key=lambda v: v.pid != configured))


def model_for_voice(s, pid: str) -> str:
    if pid in FLASH_ONLY_IDS and s.tts_model in (PLUS, FLASH):
        if not is_beijing(s.tts_base_url or ""):
            raise ValueError("此音色仅在百炼北京节点提供，请另选音色")
        return FLASH
    # Clones and custom deployments stay on the configured model, never on a
    # Flash substitution selected for a similarly named factory voice.
    return s.tts_model
