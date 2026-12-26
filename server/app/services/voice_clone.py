"""由部署者授权的百炼 voice-enrollment 适配器。账号内创建、查询和删除由路由隔离。"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import tempfile
import shutil
import subprocess
import uuid
from pathlib import Path

import httpx

from ..core.config import Settings
from .settings_store import provider_url

log = logging.getLogger("ailive.voice_clone")

# 厂商状态 -> 本地 Voice.status
_STATUS_MAP = {
    "DEPLOYING": "pending",
    "OK": "ready",
    "UNDEPLOYED": "failed",
}

# 参考音频：百炼要求 WAV(16-bit)/MP3/M4A，≤10MB，≥16kHz，推荐 10–20 秒。
# 本地上传上限比厂商更严（8MB），由 MAX_UPLOAD_BYTES 兜住；这里只做 MIME 映射。
_MIME_BY_SUFFIX = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
}

# 走厂商前的最小校验。不放宽到 10MB：MAX_UPLOAD_BYTES 已经是 8MB。
MIN_REFERENCE_BYTES = 1024


class VoiceCloneError(RuntimeError):
    """厂商侧拒绝或网络失败。消息里带原始响应片段，便于内部排障。"""


def endpoint(settings: Settings) -> str:
    """复刻接口地址。复用合成域名，只换路径。"""
    base = (settings.tts_base_url or "").rstrip("/")
    if not base:
        raise VoiceCloneError("未配置 TTS_BASE_URL（百炼形如 https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com）")
    if (settings.tts_provider or "").lower() != "qwen":
        raise VoiceCloneError("真实音色克隆仅支持已启用的百炼适配器")
    try:
        base = provider_url(base)
    except ValueError as exc:
        raise VoiceCloneError("TTS_BASE_URL 无效") from exc
    return f"{base}/api/v1/services/audio/tts/customization"


def _headers(settings: Settings) -> dict[str, str]:
    if not settings.tts_api_key:
        raise VoiceCloneError("未配置 TTS_API_KEY（音色复刻需要鉴权）")
    return {
        "Authorization": f"Bearer {settings.tts_api_key}",
        "Content-Type": "application/json",
    }


async def _call(settings: Settings, inp: dict, timeout: float = 90.0) -> dict:
    """统一的 customization POST。所有 action 都走这一个函数。"""
    payload = {"model": "voice-enrollment", "input": inp}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                endpoint(settings),
                headers=_headers(settings),
                json=payload,
            )
    except httpx.HTTPError as exc:
        raise VoiceCloneError(f"音色复刻请求失败（{type(exc).__name__}）") from exc

    if resp.status_code == 403 and "Model.AccessDenied" in resp.text:
        # 实测（2026-12-05，scripts/diagnose_voice_clone.py 四组对照）：
        # 403 只由 model=voice-enrollment 引起——把 model 换成已授权的 qwen-audio-3.1-tts-plus
        # 后，连不存在的路径都会进入业务校验（400 url error）。所以这不是「音色复刻功能未开通」，
        # 而是 voice-enrollment 这个模型未授权给当前 API Key 所属业务空间。
        # 提示必须指向正确动作，否则使用者会在「开通音色复刻」页面上白折腾。
        raise VoiceCloneError(
            "百炼拒绝了 voice-enrollment 模型（403 Model.AccessDenied）。"
            "合成模型正常说明密钥有效；请用主账号在百炼控制台 → 业务空间管理 → "
            "目标空间的模型权限/流控设置里开启 voice-enrollment 的调用权限。"
        )
    if resp.status_code != 200:
        raise VoiceCloneError(f"百炼返回 HTTP {resp.status_code}")

    try:
        body = resp.json()
    except ValueError as exc:
        raise VoiceCloneError("百炼返回非 JSON") from exc

    if not isinstance(body, dict) or "output" not in body:
        raise VoiceCloneError("百炼返回缺少 output")
    return body


def make_prefix() -> str:
    """创建时必填的前缀：仅数字字母、≤10 字符。中文名不能直接当前缀。"""
    return "cl" + uuid.uuid4().hex[:8]


def data_uri(filename: str, audio: bytes) -> str:
    """把上传的音频转成厂商接受的 Base64 Data URI。

    内部部署通常没有公网地址，``audio_url`` 那条路在这里走不通；
    Data URI 避免公开托管录音；样本仍会上传到部署者选择的服务。
    """
    if len(audio) < MIN_REFERENCE_BYTES:
        raise VoiceCloneError(f"参考音频太小（{len(audio)} 字节，至少 {MIN_REFERENCE_BYTES}）")
    suffix = Path(filename or "").suffix.lower()
    mime = _MIME_BY_SUFFIX.get(suffix, "audio/wav")
    encoded = base64.b64encode(audio).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def normalize_status(raw: str) -> str:
    """厂商状态 -> 本地状态。未知状态按 pending 处理，不误判成可用。"""
    return _STATUS_MAP.get((raw or "").strip().upper(), "pending")


async def create_voice(
    settings: Settings,
    *,
    audio: bytes | None = None,
    filename: str = "sample.wav",
    audio_url: str | None = None,
    language_hints: list[str] | None = None,
) -> str:
    """创建复刻音色，返回厂商的 ``voice_id``（此时通常还在审核中）。

    ``audio`` 与 ``audio_url`` 二选一：前者是内部上传的主路径，
    后者保留给已有公网音频的旧调用方。
    """
    if not audio and not audio_url:
        raise VoiceCloneError("必须提供参考音频（上传文件 audio 或公网 audio_url）")

    inp: dict = {
        "action": "create_voice",
        "target_model": settings.tts_model,
        "prefix": make_prefix(),
    }
    if audio is not None:
        inp["audio"] = data_uri(filename, audio)
    else:
        inp["audio"] = audio_url
    if language_hints:
        inp["language_hints"] = language_hints[:1]

    body = await _call(settings, inp)
    voice_id = (body.get("output") or {}).get("voice_id") or ""
    if not voice_id:
        raise VoiceCloneError("百炼创建音色未返回 voice_id")
    return voice_id


async def query_voice(settings: Settings, voice_id: str) -> str:
    """查询音色状态，返回归一化后的 pending/ready/failed。"""
    body = await _call(settings, {"action": "query_voice", "voice_id": voice_id})
    out = body.get("output") or {}
    return normalize_status(str(out.get("status") or ""))


async def delete_voice(settings: Settings, voice_id: str) -> bool:
    """删除厂商侧音色。失败只记日志，由调用方决定是否仍删本地记录。"""
    try:
        await _call(settings, {"action": "delete_voice", "voice_id": voice_id})
        return True
    except VoiceCloneError as exc:
        log.warning("删除厂商克隆音色失败 voice_id=%s: %s", voice_id, exc)
        return False


def probe_reference(audio: bytes, filename: str) -> dict:
    """用 ffprobe 软校验参考音频（时长/采样率/声道）。

    拿不到 ffmpeg 或解析失败时返回 ``{}``，让厂商去做最终判定——
    本地校验是体验优化，不能成为阻塞克隆的硬门槛。
    """
    exe = shutil.which(os.environ.get("FFPROBE_PATH") or "ffprobe")
    if not exe:
        return {}
    directory = tempfile.TemporaryDirectory(prefix="liora-voice-")
    suffix = Path(filename or "").suffix.lower()
    tmp = Path(directory.name) / ("sample" + (suffix if suffix in _MIME_BY_SUFFIX else ".wav"))
    try:
        tmp.write_bytes(audio)
        out = subprocess.run(
            [str(exe), "-v", "error", "-show_entries",
             "format=duration:stream=sample_rate,channels",
             "-of", "default=noprint_wrappers=1:nokey=0", str(tmp)],
            capture_output=True, text=True, timeout=12,
        )
        if out.returncode != 0:
            return {}
        info: dict = {}
        for line in out.stdout.splitlines():
            k, _, v = line.partition("=")
            if k == "duration":
                info["duration"] = float(v)
            elif k == "sample_rate" and "sample_rate" not in info:
                info["sample_rate"] = int(v)
            elif k == "channels" and "channels" not in info:
                info["channels"] = int(v)
        return info
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    finally:
        directory.cleanup()
