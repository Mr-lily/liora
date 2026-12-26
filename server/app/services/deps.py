"""服务单例依赖：LLM 网关、TTS 代理、调度引擎、弹幕缓冲。"""

from __future__ import annotations

from functools import lru_cache

from ..core.config import get_settings
from .commands import CommandHub, DanmakuBuffer, hub
from .llm import LLMGateway
from .platform_capabilities import PlatformCapabilities, build_platform_capabilities
from .scheduler import SchedulerEngine
from .tts import TTSProxy


@lru_cache
def get_llm() -> LLMGateway:
    return LLMGateway(get_settings())


@lru_cache
def get_tts() -> TTSProxy:
    return TTSProxy(get_settings())


@lru_cache
def get_buffer() -> DanmakuBuffer:
    return DanmakuBuffer()


@lru_cache
def get_platform() -> PlatformCapabilities:
    return build_platform_capabilities(get_settings(), get_llm())


@lru_cache
def get_engine() -> SchedulerEngine:
    return SchedulerEngine(get_settings(), get_llm(), hub, get_buffer(), platform=get_platform())
