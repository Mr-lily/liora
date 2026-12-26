"""运行时可改的全局设置：读库覆盖 .env，改完立即生效，不必重启服务。"""

from __future__ import annotations

from urllib.parse import urlsplit
from ipaddress import ip_address

from sqlmodel import Session, select

from ..models import AppSetting, utcnow

# 允许前端修改的键（白名单）。只放真正需要运行时调、且不需要重启就能生效的项：
# 音色是日常最常换的；语速/音调/音量跟着一起调才有意义，换音色后往往要微调。
EDITABLE_KEYS = {
    "tts_voice": "默认音色（合成时的 voice 参数）",
    "tts_speed": "语速倍数（0.5-2.0，1.0 为原速）",
    "tts_volume": "音量倍数（0-2，1.0 为原音量）",
    "tts_pitch": "音调倍数（0.5-2.0，1.0 为原调）",
    # 齿音抑制强度。为什么交给前端调：同一段 6-10kHz 能量，笔记本内置扬声器、
    # 手机外放、耳机三种设备听感差别很大，压多少算"不滋又不闷"只能在现场定。
    # 0 表示关闭抑制（完全不做后处理），负数越大压得越狠。
    "tts_deess_gain_db": "齿音抑制强度（-12 到 0 dB，0 为关闭）",
    # 开头气声前导的裁切阈值。气声平台约 -52dB、语音起音约 -20dB，
    # 阈值取中间值 -32。0 表示完全关闭裁切。
    "tts_lead_trim_db": "气声前导裁切阈值（-45 到 -22 dB，0 为关闭）",
    # 百炼的自然语言指令：控制语气、情绪、语速快慢。复刻音色的自然度很大程度
    # 取决于这句指令——官方文档明确建议在 instruction 里说明语种和期望效果，
    # 不写就按参考音频的默认语气念，听感容易发平、发硬。
    "tts_instruction": "语气指令（百炼自然语言，如「请用自然亲切的语气说，语速稍快」）",
    # 大模型：key 属于机密，只在服务端落库，接口绝不回传明文（见 routes.py 的 /llm/settings）。
    "llm_provider": "大模型服务商（mock | openai-compatible）",
    "llm_base_url": "OpenAI 兼容接口根地址（如 https://api.deepseek.com）",
    "llm_model": "模型名（如 deepseek-flash）",
    "llm_timeout_seconds": "请求超时秒数",
}

# 数值型键的取值范围，越界直接拒绝（避免有人填 100 倍速把上游打到报错）
NUMERIC_RANGES = {
    "tts_speed": (0.5, 2.0),
    "tts_volume": (0.0, 2.0),
    "tts_pitch": (0.5, 2.0),
    "tts_deess_gain_db": (-12.0, 0.0),
    "tts_lead_trim_db": (-45.0, -22.0),
    "llm_timeout_seconds": (1.0, 120.0),
}


def provider_url(raw: str, *, allow_query: bool = False) -> str:
    """An operator-selected HTTPS endpoint, or an HTTP loopback for a local model."""
    url = (raw or "").strip()
    if not url or any(ord(ch) <= 32 or ord(ch) == 127 for ch in url) or "\\" in url:
        raise ValueError("服务地址为空或格式不正确")
    parsed = urlsplit(url)
    host = parsed.hostname
    if not host or parsed.username is not None or parsed.password is not None or parsed.fragment or (not allow_query and parsed.query):
        raise ValueError("请使用不带凭据、查询参数或片段的独立服务地址")
    _ = parsed.port  # rejects malformed ports
    if parsed.scheme == "https":
        return url
    try:
        loopback = ip_address(host).is_loopback
    except ValueError:
        loopback = host.lower() == "localhost"
    if parsed.scheme == "http" and loopback:
        return url
    raise ValueError("服务地址必须是 HTTPS；仅本机回环地址可使用 HTTP")


def provider_auth(endpoint: str, key: str) -> dict[str, str]:
    """Only loopback adapters may omit a credential."""
    host = urlsplit(provider_url(endpoint)).hostname or ""
    if key and key.strip():
        return {"Authorization": f"Bearer {key.strip()}"}
    try:
        local = ip_address(host).is_loopback
    except ValueError:
        local = host.lower() == "localhost"
    if not local:
        raise ValueError("远程服务未配置 API Key")
    return {}


def get_overrides(session: Session) -> dict[str, str]:
    # 仅全局配置进入运行时缓存，排除账号私有的直播间备注。
    rows = session.exec(select(AppSetting).where(AppSetting.key.in_(EDITABLE_KEYS.keys()))).all()
    return {r.key: r.value for r in rows}


def get_value(session: Session, key: str, default: str = "") -> str:
    row = session.get(AppSetting, key)
    return row.value if row else default


_tts_generation = 0


def tts_generation() -> int:
    """In-flight guard only. Disk cache identity stays content-based across restarts."""
    return _tts_generation


def set_value(session: Session, key: str, value: str) -> AppSetting:
    """写入或更新一个覆盖值。传空串表示清除覆盖、回到 .env 的配置。"""
    if key not in EDITABLE_KEYS:
        raise KeyError(f"不允许修改的设置项：{key}")
    global _tts_generation
    row = session.get(AppSetting, key)
    changed = row is None or row.value != value
    if row is None:
        row = AppSetting(key=key, value=value)
    else:
        row.value = value
        row.updated_at = utcnow()
    session.add(row)
    session.commit()
    if changed and key.startswith("tts_"):
        _tts_generation += 1
        invalidate()
    session.refresh(row)
    return row


def validate(key: str, value: str) -> str:
    """校验并规整一个设置值，返回要落库的字符串。非法时抛 ValueError。"""
    if key not in EDITABLE_KEYS:
        raise ValueError(f"不允许修改的设置项：{key}")
    v = (value or "").strip()
    if key in NUMERIC_RANGES:
        if not v:
            return ""                      # 空串 = 清除覆盖
        try:
            num = float(v)
        except ValueError:
            raise ValueError(f"{key} 必须是数字") from None
        lo, hi = NUMERIC_RANGES[key]
        # 裁切阈值的 0 是约定的「关闭裁切」，单独放行，不落在 [-45,-22] 区间里。
        if num == 0 and key == "tts_lead_trim_db":
            return "0"
        if key == "llm_timeout_seconds" and v == "":
            return ""
        if not (lo <= num <= hi):
            raise ValueError(f"{key} 必须在 {lo} 到 {hi} 之间，或填 0 关闭")
        return repr(num)
    if key == "llm_provider" and v and v not in ("mock", "openai-compatible"):
        raise ValueError("llm_provider 只能是 mock 或 openai-compatible")
    if key == "llm_base_url" and v:
        return provider_url(v)
    # 百炼对 instruction 有长度上限（CosyVoice 100 字符，汉字按 2 算）。
    # 统一按最严的 100 个字符位收口，超了直接拒，别等厂商报 400 再猜。
    if key == "tts_instruction" and v:
        weight = sum(2 if ord(ch) > 0x2E80 else 1 for ch in v)
        if weight > 100:
            raise ValueError(f"tts_instruction 太长了（约 {weight}/100 字符位），请精简")
    return v


# ---------------------------------------------------------------- 进程内缓存
# TTS 合成路径每次都要发音色/语速，不能每条都开一个 Session 查库。
# 用一个极短的 TTL 缓存：前端改完最多 3 秒生效，避免为此引入跨模块的事件通知。
# LLM 的 key 每次问答都要读，3 秒缓存会让刚改的配置有最多 3 秒不生效，
# 但相比每轮弹幕都查一次库，这个延迟可以接受；保存后会显式 invalidate()。
_CACHE_TTL_SECONDS = 3.0
_cache: dict[str, str] | None = None
_cache_at = 0.0


def _refresh_cache() -> None:
    global _cache, _cache_at
    import time as _time
    from ..db.session import engine as _engine

    try:
        with Session(_engine) as s:
            _cache = get_overrides(s)
    except Exception:                      # 建表前的极早期调用：当作没有覆盖
        _cache = {}
    _cache_at = _time.monotonic()


def effective(key: str, default: str = "") -> str:
    """读一个设置的有效值：库里的覆盖值优先，没有就用 .env 的值。"""
    import time as _time

    global _cache
    if _cache is None or _time.monotonic() - _cache_at > _CACHE_TTL_SECONDS:
        _refresh_cache()
    v = (_cache or {}).get(key, "")
    return v if v.strip() else default


def invalidate() -> None:
    """改完设置后调用，让下一次读立即拿到新值。"""
    global _cache
    _cache = None
