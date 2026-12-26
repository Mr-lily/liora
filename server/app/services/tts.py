"""可配置的语音合成；默认本地静音验线，真实上游失败不会假装已合成。"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import struct
import time
import wave
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urlsplit
from tempfile import NamedTemporaryFile

import httpx

from ..core.config import Settings
from . import settings_store, voice_catalog
from .audio_post import apply_tts_postprocess
from .lead_trim import trim_leading_silence

log = logging.getLogger("ailive.tts")

# edge 降级时优先用的音色：若 tts_voice 看起来是 edge 的神经音色就用它，否则用这个默认值
_EDGE_DEFAULT_VOICE = "zh-CN-YunxiNeural"

# 上游连续失败后短路多久（秒）：密钥失效时每一句都要先白打一次上游再降级，
# 实时合成会因此慢一倍，而且成功的那一半永远等不到。连续失败到这个次数就跳过上游。
_TRIP_AFTER_FAILURES = 3
_TRIP_SECONDS = 60.0


def audio_revision(tts) -> str:
    """Public, versioned, opaque token: never expose vendor settings or instructions."""
    if not hasattr(tts, "synth_signature"):
        return ""
    return "a2-" + hashlib.sha256(tts.synth_signature().encode()).hexdigest()[:24]


def audio_stamp(tts) -> tuple[str, int]:
    # The generation also catches A -> B -> A while an old provider call was still pending.
    return audio_revision(tts), settings_store.tts_generation()


def degraded_cache_key(key: str, actual: str) -> str:
    return hashlib.sha256(f"{key}|{actual}".encode()).hexdigest()


def write_cached_audio(target: Path, audio: bytes) -> None:
    """Publish only a complete TTS cache file, even if a consumer arrives during warm-up."""
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(dir=target.parent, prefix=".tts-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(audio)
        # If the on-demand waiter already published the same key, leave its
        # complete file alone (important when Windows is serving an open handle).
        if not target.is_file() or target.stat().st_size == 0:
            temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class TTSProxy:
    def __init__(self, settings: Settings):
        self.settings = settings
        # 付费上游的健康状态；进程级即可，不需要落库
        self._fail_streak = 0
        self._skip_until = 0.0
        self._extension_streak = 0
        self._extension_skip_until = 0.0
        # 同一句的并发合成去重（single-flight）。键是 cache_key，
        # 值是「正在合成」的 Task，谁先到谁发起，后来的直接等同一个结果。
        self._inflight: dict[str, asyncio.Task] = {}
        # 本次合成**实际**走的厂商。正常等于 settings.tts_provider，
        # 上游失败降级到 edge 时变成 "edge"。用 ContextVar 而不是实例属性：
        # 预合成是 4 路并发，实例属性会被别的协程覆盖，记错归属。
        # 存在的理由：降级产物（edge 24kHz、edge 音色）若按 qwen 的指纹落库，
        # is_fresh 会一直判它有效，那句就永远播 edge 声音且再不会重试上游。
        self._actual_provider: ContextVar[str] = ContextVar("tts_actual_provider", default="")

    def actual_signature(self) -> str:
        """本次合成实际产物的指纹：正常走 synth_signature()，降级则带 degraded 标记。

        降级音色（edge）与主厂商音色（qwen）是两套完全不同的音色与采样率，
        必须落成不同的指纹，否则预合成会把降级产物当成「当前配置的产物」永久复用，
        用户表现为「个别句子声音不一样，而且怎么改配置都不变」。
        """
        used = (self._actual_provider.get() or "").strip().lower()
        configured = (self.settings.tts_provider or "mock").lower()
        if used and used != configured:
            return f"degraded:{used}"
        return self.synth_signature()

    async def synthesize_cached(self, text: str, provider_voice_id: str) -> tuple[bytes, str, int]:
        """同一句并发只打一次上游。

        为什么需要：一条弹幕命中话术库时，服务端下发前会并行「预热合成」，
        而客户端收到 SPEAK 后又会立刻请求 /audio/synthesize 要同一句音频。
        两个请求几乎同时到达，若各合成一次，就是一次白烧的付费调用，
        而且两边都要等满 2 秒——本来能省的时间又被自己消耗掉了。
        """
        key = f"{settings_store.tts_generation()}:{self.cache_key(text, provider_voice_id)}"
        task = self._inflight.get(key)
        if task is None:
            async def produce():
                result = await self.synthesize(text, provider_voice_id)
                return result, self._actual_provider.get()

            task = asyncio.ensure_future(produce())
            self._inflight[key] = task
            task.add_done_callback(lambda t, k=key: self._inflight.pop(k, None))
        # shield：某个等待方被取消（客户端断开）不该把别人正等的结果一起取消
        result, provider_used = await asyncio.shield(task)
        self._actual_provider.set(provider_used)
        return result

    def _mock_wav(self, duration_ms: int = 1500) -> bytes:
        """生成一段 16kHz 单声道 16bit 静音 WAV，用于打通链路与客户端解码验证。"""
        sample_rate = 16000
        n = int(sample_rate * duration_ms / 1000)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sample_rate)
            w.writeframes(struct.pack("<" + "h" * n, *([0] * n)))
        return buf.getvalue()

    async def synthesize(self, text: str, provider_voice_id: str, fmt: str | None = None) -> tuple[bytes, str, int]:
        """返回 (音频字节, 扩展名, 时长毫秒)。"""
        s = self.settings
        fmt = fmt or s.tts_format
        provider = (s.tts_provider or "mock").lower()
        voice = provider_voice_id if provider == "qwen" else (provider_voice_id or s.tts_voice)
        # 先记成配置的厂商，后面的降级分支会把它改掉。
        # 这条记录决定这次产物落库用哪个指纹（见 actual_signature）。
        self._actual_provider.set(provider)

        if provider == "mock":
            return self._mock_wav(), "wav", 1500

        if provider == "minimax":
            return await self._with_fallback(provider, text, self._voice_for("minimax", voice), self._synthesize_minimax)

        if provider == "qwen":
            return await self._with_fallback(provider, text, self._voice_for("qwen", voice), self._synthesize_qwen)

        if provider == "azure":
            return await self._with_fallback(provider, text, self._edge_voice(voice), self._synthesize_azure)
        if provider not in {"openai-compatible"}:
            raise RuntimeError("不支持的 TTS_PROVIDER；微软神经语音请使用已授权的 azure 服务")
        return await self._with_fallback(provider, text, voice, self._synthesize_openai)

    def _edge_voice(self, voice: str) -> str:
        """判断传进来的音色是不是 edge 的神经音色，不是就退回默认，免得用 MiniMax 音色调 edge 必失败。"""
        v = (voice or "").strip()
        return v if v.endswith("Neural") else _EDGE_DEFAULT_VOICE

    def _voice_for(self, provider: str, voice: str) -> str:
        """把库里存的音色 ID 转成当前厂商认识的那个。

        必须做这层转换：音色是跟着「建库时用的厂商」存下来的，
        `voices` 表里现在还是 zh-CN-YunxiNeural 这类 edge ID。
        换成百炼后直接把 edge ID 发过去会得到 400，
        然后每一句都降级回 edge——表面配置换了，实际播的还是旧厂商音频。
        用户明确改过的音色（库里新填的百炼 ID）会原样保留。
        """
        v = (voice or "").strip()
        if provider == "azure":
            return self._edge_voice(v)
        if provider == "qwen":
            # A clone belongs to the task that explicitly selected it. The
            # instance-wide fallback cannot borrow another account's clone.
            if voice_catalog.is_private_voice(v) and not v.startswith("clone-"):
                return v
            if v in voice_catalog.FLASH_ONLY_IDS and (self.settings.tts_model not in (voice_catalog.PLUS, voice_catalog.FLASH)
                                                     or not voice_catalog.is_beijing(self.settings.tts_base_url)):
                v = ""  # stale choice after deployment moves region; no implicit Flash entitlement
            if (v and v == self.settings.tts_voice) or v in voice_catalog.SHARED_IDS | voice_catalog.FLASH_ONLY_IDS:
                return v
            return voice_catalog.instance_default(self.settings)
        if provider == "minimax":
            return v if v and not v.endswith("Neural") else settings_store.effective("tts_voice", self.settings.tts_voice)
        return v or settings_store.effective("tts_voice", self.settings.tts_voice)

    async def _with_fallback(self, provider: str, text: str, voice: str, fn) -> tuple[bytes, str, int]:
        """真实合成失败时短路并明确返回不可用，绝不经其他平台偷偷转发。

        上游连续失败到 _TRIP_AFTER_FAILURES 次后短路 _TRIP_SECONDS 秒，期间直接走降级路径。
        密钥失效这类问题会让每句都白打一次上游（实测多花 1~2 秒），短路把这部分延迟拿回来。
        """
        s = self.settings
        fb = "none"

        extension = provider == "qwen" and voice_catalog.model_for_voice(s, voice) != s.tts_model
        if time.monotonic() < (self._extension_skip_until if extension else self._skip_until):
            return await self._degrade(provider, text, fb, "上游短路中")

        try:
            out = await fn(text, voice)
            if extension:
                self._extension_streak = 0
            else:
                self._fail_streak = 0
            return out
        except Exception as exc:  # noqa: BLE001
            if extension:
                self._extension_streak += 1
                if self._extension_streak >= _TRIP_AFTER_FAILURES:
                    self._extension_skip_until = time.monotonic() + _TRIP_SECONDS
                    self._extension_streak = 0
                return await self._degrade(provider, text, fb, type(exc).__name__)
            self._fail_streak += 1
            if self._fail_streak >= _TRIP_AFTER_FAILURES:
                self._skip_until = time.monotonic() + _TRIP_SECONDS
                log.error(
                    "TTS(%s) 连续 %s 次失败，接下来 %s 秒直接走降级（%s）。最后一次错误：%s",
                    provider, self._fail_streak, int(_TRIP_SECONDS), fb, type(exc).__name__,
                )
                self._fail_streak = 0
            return await self._degrade(provider, text, fb, type(exc).__name__)

    async def _degrade(self, provider: str, text: str, fb: str, reason: str) -> tuple[bytes, str, int]:
        # No silent or third-party fallback: never send the same text and a
        # provider-specific credential to an unrelated service.
        log.warning("TTS(%s) 合成失败 (%s)", provider, reason)
        raise RuntimeError("语音上游不可用，请检查所选服务、模型、音色和凭据")

    def upstream_health(self) -> dict:
        """给 /health 用：能看到付费上游是不是正在被短路，不用翻日志。"""
        remain = max(0.0, self._skip_until - time.monotonic())
        return {
            "provider": (self.settings.tts_provider or "").lower(),
            "fallback": (self.settings.tts_fallback_provider or "").lower(),
            "fail_streak": self._fail_streak,
            "short_circuit_seconds_remaining": int(remain),
        }

    async def _synthesize_qwen(self, text: str, voice: str) -> tuple[bytes, str, int]:
        """阿里云百炼 Qwen-Audio-TTS：非流式，返回 24 小时有效的音频 URL，再下载字节。

        端点不是 OpenAI 兼容层：`/compatible-mode/v1/audio/speech` 会 404，
        真实路径是 `/api/v1/services/audio/tts/SpeechSynthesizer`（见
        https://help.aliyun.com/zh/model-studio/qwen-audio-tts-http-api ）。
        域名形如 `https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com`。
        """
        s = self.settings
        if not s.tts_api_key:
            raise RuntimeError("未配置 TTS_API_KEY（百炼需要鉴权）")
        if not s.tts_base_url:
            raise RuntimeError("未配置 TTS_BASE_URL（百炼形如 https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com）")

        fmt = s.tts_audio_format or "mp3"
        # 音色由 synthesize() 里的 _voice_for() 统一解析：任务选的音色（含克隆音色
        # qwen-audio-* / cosyvoice-*）原样透传，只有音色为空或无效时才落到设置页的
        # 全局音色（_voice_for 内部已经读过 settings_store.effective）。
        # 这里绝不能再覆盖一次——否则任务选的克隆音色会被全局音色顶掉，
        # 表现为「选了克隆音色，播出来还是原来的声音」。
        # 语速/音量/音调仍允许前端运行时改（存 app_settings 表），覆盖值优先于 .env。
        speed = float(settings_store.effective("tts_speed", str(s.tts_speed)) or s.tts_speed)
        volume = float(settings_store.effective("tts_volume", str(s.tts_volume)) or s.tts_volume)
        pitch = float(settings_store.effective("tts_pitch", str(s.tts_pitch)) or s.tts_pitch)
        payload: dict = {
            "model": voice_catalog.model_for_voice(s, voice),
            "input": {
                "text": text,
                "voice": voice,
                # 采样率取 48k：源音频采样率越高，客户端重采样到设备时钟的余量越大
                "format": fmt,
                "sample_rate": s.tts_sample_rate,
            },
        }
        # 语气指令：复刻音色的自然度主要靠这句自然语言指令拉起来。
        # 官方文档明确建议在 instruction 里说明合成语种和期望效果，不写就按
        # 参考音频的默认语气念，听感容易发平、发硬。允许前端运行时覆盖。
        # 注意：language_hints 是「克隆」接口的参数，合成接口不认，别搬过来。
        instruction = settings_store.effective("tts_instruction", s.tts_instruction)
        if instruction:
            payload["input"]["instruction"] = instruction
        # volume 是 0-100 整数；rate/pitch 是 0.5-2.0 浮点。三家厂商语义不同，这里单独映射。
        if volume is not None:
            payload["input"]["volume"] = int(max(0, min(100, round(volume * 50))))
        if speed:
            payload["input"]["rate"] = max(0.5, min(2.0, float(speed)))
        if pitch:
            payload["input"]["pitch"] = max(0.5, min(2.0, float(pitch)))

        base = settings_store.provider_url(s.tts_base_url).rstrip("/")
        url = f"{base}/api/v1/services/audio/tts/SpeechSynthesizer"
        timeout = max(s.tts_timeout_seconds, 30.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {s.tts_api_key}", "Content-Type": "application/json"},
                json=payload,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"百炼返回 HTTP {resp.status_code}")
            data = resp.json()

        output = data.get("output") or {}
        audio_node = output.get("audio") or {}
        audio_url = audio_node.get("url") or ""
        if not audio_url:
            # 非流式且没有 URL，一般是被平台拒绝或文本为空，把原始响应带出来便于排查
            raise RuntimeError("百炼没有返回音频地址")

        # Signed audio links may be on an OSS/CDN domain. Administrators
        # must name that domain explicitly. Never forward the synthesis token.
        a = urlsplit(settings_store.provider_url(audio_url, allow_query=True))
        b = urlsplit(base)
        allowed = {h.strip().lower() for h in (getattr(s, "tts_audio_hosts", "") or "").split(",") if h.strip()}
        if (a.scheme, a.hostname, a.port) != (b.scheme, b.hostname, b.port):
            if a.scheme != "https" or a.port not in (None, 443) or a.hostname.lower() not in allowed:
                raise RuntimeError("音频不在已配置的 TTS_AUDIO_HOSTS 中")
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            async with client.stream("GET", audio_url) as response:
                response.raise_for_status()
                buf = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(buf) + len(chunk) > 16 * 1024 * 1024:
                        raise RuntimeError("音频超出下载上限")
                    buf.extend(chunk)
                audio = bytes(buf)
        if not audio:
            raise RuntimeError("百炼返回空音频")

        # 音频 URL 走 OSS，实测 24kHz 单声道 mp3 约 160kbps；用配置码率估时长，
        # 偏差对占麦门控不构成影响（门控本身留了 1.5 秒余量）。
        # 齿音抑制：百炼的 6-10kHz 比 edge 亮 5-7dB，扬声器上听成"滋"。
        # 后处理耗时 0.1 秒，失败自动退回原音频。
        audio = await apply_tts_postprocess(audio, fmt, s)
        # 裁掉说话前的气声前导：录屏证实观众听到的第一声"滋"就是它，
        # 且 24/24 条合成文件都有。裁切失败自动退回，不影响播报可用性。
        audio = await trim_leading_silence(audio, fmt, s)
        duration_ms = _estimate_duration_ms(audio, fmt, s.tts_bitrate or 160_000)
        return audio, fmt, duration_ms

    async def _synthesize_minimax(self, text: str, voice: str) -> tuple[bytes, str, int]:
        """MiniMax T2A v2：POST /v1/t2a_v2，响应里的 data.audio 是十六进制字符串。"""
        s = self.settings
        if not s.tts_api_key:
            raise RuntimeError("未配置 TTS_API_KEY（MiniMax 需要鉴权）")
        url = f"{settings_store.provider_url(s.tts_base_url).rstrip('/')}/v1/t2a_v2"
        if s.tts_minimax_group_id:
            url = f"{url}?GroupId={s.tts_minimax_group_id}"

        voice_setting: dict = {
            "voice_id": voice,
            "speed": s.tts_speed,
            "vol": s.tts_volume,
            "pitch": s.tts_pitch,
        }
        if s.tts_emotion:
            voice_setting["emotion"] = s.tts_emotion
        payload = {
            "model": s.tts_model,
            "text": text,
            "stream": False,
            "voice_setting": voice_setting,
            "audio_setting": {
                "sample_rate": s.tts_sample_rate,
                "bitrate": s.tts_bitrate,
                "format": s.tts_audio_format,
                "channel": 1,
            },
        }
        async with httpx.AsyncClient(timeout=s.tts_timeout_seconds) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {s.tts_api_key}", "Content-Type": "application/json"},
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()

        base = data.get("base_resp") or {}
        code = base.get("status_code", 0)
        if code:
            raise RuntimeError("MiniMax 未完成合成")

        audio_hex = (data.get("data") or {}).get("audio") or ""
        if not audio_hex:
            raise RuntimeError("MiniMax 返回空音频")
        audio = bytes.fromhex(audio_hex)

        fmt = s.tts_audio_format or "mp3"
        extra = data.get("extra_info") or {}
        try:
            duration_ms = int(extra.get("audio_length") or 0)
        except (TypeError, ValueError):
            duration_ms = 0
        if duration_ms <= 0:
            duration_ms = _estimate_duration_ms(audio, fmt, s.tts_bitrate)
        return audio, fmt, duration_ms

    async def _synthesize_openai(self, text: str, voice: str) -> tuple[bytes, str, int]:
        """OpenAI 兼容的 /audio/speech 端点。"""
        s = self.settings
        if not s.tts_base_url:
            raise RuntimeError("未配置 TTS_BASE_URL")
        if not s.tts_model.strip() or not (voice or "").strip():
            raise RuntimeError("请配置 TTS_MODEL 和 TTS_VOICE")
        # Unauthenticated self-hosted models are allowed only on loopback.
        endpoint = settings_store.provider_url(s.tts_base_url)
        headers = settings_store.provider_auth(endpoint, s.tts_api_key)
        fmt = s.tts_format
        async with httpx.AsyncClient(timeout=s.tts_timeout_seconds) as client:
            resp = await client.post(
                f"{endpoint.rstrip('/')}/audio/speech",
                headers=headers,
                json={"model": s.tts_model, "voice": voice, "input": text, "response_format": fmt},
            )
            resp.raise_for_status()
            audio = resp.content
            if not audio or "json" in resp.headers.get("content-type", "").lower() or "text/" in resp.headers.get("content-type", "").lower():
                raise RuntimeError("语音接口没有返回音频")
        return audio, fmt, _estimate_duration_ms(audio, fmt, s.tts_bitrate)

    async def _synthesize_azure(self, text: str, voice: str) -> tuple[bytes, str, int]:
        """Official Azure Speech REST service. Does not invoke the browser read-aloud service."""
        from xml.etree.ElementTree import Element, SubElement, tostring
        s = self.settings
        base = settings_store.provider_url(s.tts_base_url).rstrip("/")
        if not s.tts_api_key.strip():
            raise RuntimeError("Azure Speech 需要 TTS_API_KEY")
        xml_ns = "http://www.w3.org/XML/1998/namespace"
        lang = "-".join(voice.split("-")[:2])
        ssml = Element("speak", {"version":"1.0", f"{{{xml_ns}}}lang":lang,
                                 "xmlns":"http://www.w3.org/2001/10/synthesis"})
        vnode = SubElement(ssml, "voice", {"name":voice})
        speed = float(settings_store.effective("tts_speed", str(s.tts_speed)))
        phrase = SubElement(vnode, "prosody", {"rate": f"{max(0.5, min(2, speed)):.2f}"})
        phrase.text = text
        headers = {"Ocp-Apim-Subscription-Key":s.tts_api_key, "Content-Type":"application/ssml+xml",
                   "X-Microsoft-OutputFormat":"audio-24khz-48kbitrate-mono-mp3", "User-Agent":"Liora"}
        async with httpx.AsyncClient(timeout=s.tts_timeout_seconds, follow_redirects=False) as client:
            r = await client.post(base + "/cognitiveservices/v1", headers=headers, content=tostring(ssml, encoding="utf-8"))
            r.raise_for_status()
            if not r.content or not r.headers.get("content-type","").lower().startswith(("audio/", "application/octet-stream")):
                raise RuntimeError("Azure Speech 没有返回音频")
            data = r.content
        data = await apply_tts_postprocess(data, "mp3", s)
        data = await trim_leading_silence(data, "mp3", s)
        return data, "mp3", _estimate_duration_ms(data, "mp3", 48000)

    def cache_key(
        self,
        text: str,
        voice: str,
        *,
        scope: str = "",
        answer_version: str = "",
    ) -> str:
        """音频缓存键。**必须包含合成参数指纹。**

        原来只有 voice|text，结果是实时合成接口（/audio/synthesize）改完
        音色/语速/齿音抑制后仍然命中旧文件：它只按 cache_key 找文件，不查
        AudioItem.synth_sig，于是"调了没反应"。把指纹并进键里，改任何一项
        参数都会算出一个新键，旧文件自然不再被复用。
        FAQ 预热传入 `scope`（服务器/账号隔离）和 `answer_version`（答案版本）后，
        同样并入缓存键，确保换账号/换服务器/改答案均立即失效。
        """
        if self.settings.tts_provider.lower() == "qwen":
            resolved = self._voice_for("qwen", voice)
            voice = f"{voice_catalog.model_for_voice(self.settings, resolved)}|{resolved}"
        if scope or answer_version:
            raw = f"{scope}|{answer_version}|{voice}|{self.synth_signature()}|{text}"
        else:
            raw = f"{voice}|{self.synth_signature()}|{text}"
        return hashlib.sha256(raw.encode()).hexdigest()

    def synth_signature(self) -> str:
        """当前合成参数的指纹，用来判断某个音频是不是「这一套配置」产出的。

        为什么要它：cache_key 只含 voice|text，换厂商后同样的文本+音色会算出同一个键，
        于是沿用上一家厂商的旧音频。edge 产出 24kHz/48kbps、百炼产出 48kHz/256kbps，
        用户以为换了 TTS，实际听到的还是旧文件——这是换接口时最容易漏的一环。
        采样率与格式也进来，这样改 TTS_SAMPLE_RATE 同样会让旧文件失效。
        """
        s = self.settings
        provider = (s.tts_provider or "mock").lower()
        parts = [
            provider,
            s.tts_model or "",
            hashlib.sha256((s.tts_base_url or "").encode()).hexdigest()[:12],
            settings_store.effective("tts_voice", s.tts_voice or ""),
            s.tts_audio_format or "",
            str(s.tts_sample_rate or 0),
            # 齿音抑制参数也必须进指纹：否则调完抑制，预合成的旧音频仍被判为
            # 「这一套配置产出的」而被继续复用，听感上等于改动没生效。
            # 抑制强度取"运行时生效值"而不是 .env 值：前端改了强度却没进指纹的话，
            # 预合成的旧音频会被判为依然有效，用户会觉得"调了没反应"。
            f"deess:{int(bool(s.tts_deess))}:{s.tts_deess_freq}:"
            f"{settings_store.effective('tts_deess_gain_db', '') or s.tts_deess_gain_db}:{s.tts_deess_q}",
            f"hp:{s.tts_highpass_hz}",
            # 气声前导裁切开关与阈值进指纹：改完必须从上游重合成，
            # 否则缓存里的旧文件还带着"滋"，用户会以为改动没生效。
            f"trim:{int(bool(s.tts_lead_trim))}:{settings_store.effective('tts_lead_trim_db', '') or s.tts_lead_trim_db}",
            # 语速/音量/音调也是"这套配置"的一部分：前端调完语速若不进指纹，
            # 预合成的旧音频仍会被判有效，用户点完"应用"听不出任何变化。
            f"speed:{settings_store.effective('tts_speed', '') or s.tts_speed}",
            f"volume:{settings_store.effective('tts_volume', '') or s.tts_volume}",
            f"pitch:{settings_store.effective('tts_pitch', '') or s.tts_pitch}",
            # 语气指令直接改变语气、语速和情绪，产物必然不同。不进指纹的话，
            # 用户调完指令点「应用」，预合成的旧音频仍被判有效，听感上等于没生效。
            f"ins:{settings_store.effective('tts_instruction', s.tts_instruction or '')}",
            # 后处理管线版本号。**这一项存在的理由和上面几项不同**：上面记的是
            # 「参数取值」，这里记的是「代码行为」。参数没变、但后处理链本身改了
            # （新增/调整了裁切、淡入、滤波的实现），旧文件听感依旧不对，却因为
            # 参数一模一样被判为「同一套配置产出」而永久复用 —— 现场表现就是
            # 「改了代码、重启了、开头那声『滋』还在」。
            # 实测事故：audio_items 里 79 条记录全部是 09:33 生成的，那时
            # lead_trim 还没接进合成链，音频里带着 170~210ms 的气声前导；
            # 之后指纹里才加上 trim 字段，于是这批旧文件一直被复用、一直没重合成。
            # 以后**只要改动了 tts.py / audio_post.py / lead_trim.py 的音频处理
            # 行为，就把这个数字加一**，让所有旧音频自动失效并重合成。
            # v3：lead_trim 改走临时文件落盘，修回丢失的 mp3 Xing/Info 帧——
            #     没有它播放器不跳过 12ms 编码器延迟，裁切成果等于白做。
            "post:v3",
            "cache-schema:2",  # v1 batch completion could label an old-speed file with a newer key
            f"voice-catalog:1:{voice_catalog.is_beijing(s.tts_base_url)}",
        ]
        return "|".join(parts)


def _mp3_bitrate(audio: bytes) -> int:
    """从首个 MP3 帧头读出真实码率（bps），读不到返回 0。

    为什么必须读真实值：各厂商默认码率差很多（edge 48k、百炼实测 256k），
    用配置里的固定值估算会导致时长偏差 60% 量级。时长又被占麦门控直接使用，
    估长会让每句多等几秒，整条播报节奏被拖慢。
    """
    # MPEG Audio 帧头：FF Ex/Fx，随后 1 位版本、2 位层、1 位保护、4 位码率索引
    table_v1_l3 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]  # kbps
    table_v2_l3 = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0]

    start = 0
    # 跳过 ID3v2 标签：百炼/多数编码器都会在文件头写 ID3（前 3 字节是 "ID3"），
    # 标签内部同样可能出现 0xFF 0xEx，不跳过就会扫到假帧头读出错误码率。
    if len(audio) > 10 and audio[:3] == b"ID3":
        size = (audio[6] & 0x7F) << 21 | (audio[7] & 0x7F) << 14 | (audio[8] & 0x7F) << 7 | (audio[9] & 0x7F)
        start = 10 + size

    limit = min(len(audio) - 4, start + 16384)
    for i in range(max(0, start), max(0, limit)):
        if audio[i] != 0xFF or (audio[i + 1] & 0xE0) != 0xE0:
            continue
        version = (audio[i + 1] >> 3) & 0x03  # 3=MPEG1, 2=MPEG2, 0=MPEG2.5
        layer = (audio[i + 1] >> 1) & 0x03  # 1=Layer3
        if version == 1 or layer != 1:
            continue  # 只处理常见的 Layer III
        idx = (audio[i + 2] >> 4) & 0x0F
        table = table_v1_l3 if version == 3 else table_v2_l3
        kbps = table[idx]
        if kbps:
            return kbps * 1000
    return 0


def _estimate_duration_ms(audio: bytes, fmt: str, bitrate: int = 128_000) -> int:
    if fmt == "wav" and len(audio) > 44:
        try:
            with wave.open(io.BytesIO(audio)) as w:
                frames = w.getnframes()
                rate = w.getframerate()
                return int(frames * 1000 / rate) if rate else 0
        except Exception:  # noqa: BLE001
            return 0
    # mp3 按时长 = 字节数 * 8 / 码率。优先用帧头里的真实码率，读不到才退回配置值。
    if fmt == "mp3":
        real = _mp3_bitrate(audio)
        rate = real or bitrate
        if rate > 0:
            return int(len(audio) * 8 / rate * 1000)
    return 0
