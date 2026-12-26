"""合成后的音频后处理：压齿音、去次声。

为什么需要：百炼（Qwen）的 6-10kHz 气声比 edge 亮 5-7dB（实测中位差
4-6k +4.7dB、6-8k +5.6dB、8-10k +6.8dB），笔记本和手机扬声器上会听成"滋"声。
这不是文件损坏——削波、直流、帧间隙、起音台阶都已逐项排除，
纯粹是这一段的能量偏高。

用 ffmpeg 而不是 numpy 自研滤波：ffmpeg 已在部署依赖里（ffprobe 也用它），
一次后处理实测 0.1 秒，相对 2 秒的合成耗时可以忽略。
ffmpeg 不存在时直接返回原音频并在日志里说明，不阻断播报。
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..core.config import Settings

log = logging.getLogger("ailive.audio_post")

# 后处理超时：正常 0.1 秒，给足余量但别让一句卡住主循环
_TIMEOUT_SECONDS = 15.0


def ffmpeg_path() -> str | None:
    """找 ffmpeg 可执行文件。找不到返回 None（由调用方决定降级）。"""
    return shutil.which("ffmpeg")


def _effective_gain(settings: Settings) -> float:
    """抑制强度：前端覆盖值优先，其次 .env/默认值。0 表示不做抑制。

    为什么允许前端覆盖：同一段 6-10kHz 能量在笔记本外放、手机外放、耳机上
    听感差别很大，压到"不滋又不闷"只能在现场试。实测 -6dB 时 6-8k 降 5.3dB
    而 0-4k 只动 0.04dB（人声不受损），-9dB 更彻底但可能发闷。
    """
    from . import settings_store

    raw = settings_store.effective("tts_deess_gain_db", "")
    if raw:
        try:
            return float(raw)
        except (TypeError, ValueError):
            pass
    return float(settings.tts_deess_gain_db or 0)


def _filter_chain(settings: Settings, gain: float) -> str:
    parts: list[str] = []
    hp = int(settings.tts_highpass_hz or 0)
    if hp > 0:
        parts.append(f"highpass=f={hp}")
    # equalizer 的 width_type=o（octave）配 width 表示带宽倍数，与中心频率无关，
    # 这样换采样率也不会让滤波形状跑掉。
    q = max(0.1, float(settings.tts_deess_q or 1.0))
    freq = int(settings.tts_deess_freq or 0)
    if gain < 0 and freq > 0:
        parts.append(f"equalizer=f={freq}:width_type=o:width={q}:g={gain}")
    return ",".join(parts)


async def apply_tts_postprocess(audio: bytes, fmt: str, settings: Settings) -> bytes:
    """对合成产物做后处理；返回新的音频字节。

    任何一步不成立（开关关着、没有 ffmpeg、ffmpeg 失败、输出为空）都原样返回，
    绝不让后处理成为播报失败的原因——它的收益是听感，代价不能是可用性。
    """
    if not settings.tts_deess:
        return audio
    if fmt not in ("mp3", "wav"):
        return audio
    gain = _effective_gain(settings)
    if gain >= 0:                       # 前端把强度调到 0 = 关掉抑制
        return audio
    chain = _filter_chain(settings, gain)
    if not chain:
        return audio
    exe = ffmpeg_path()
    if not exe:
        log.warning("未找到 ffmpeg，跳过齿音抑制（音频将保持原始高频）")
        return audio

    loop = asyncio.get_running_loop()
    tmpdir = Path(tempfile.mkdtemp(prefix="tts_post_"))
    src = tmpdir / f"in.{fmt}"
    dst = tmpdir / f"out.{fmt}"
    try:
        src.write_bytes(audio)

        def _run() -> None:
            codec = ["-c:a", "libmp3lame", "-b:a", "192k"] if fmt == "mp3" else ["-c:a", "pcm_s16le"]
            subprocess.run(
                [exe, "-v", "error", "-y", "-i", str(src), "-af", chain, *codec, str(dst)],
                capture_output=True,
                timeout=_TIMEOUT_SECONDS,
                check=True,
            )

        await loop.run_in_executor(None, _run)
        if not dst.is_file() or dst.stat().st_size == 0:
            log.warning("齿音抑制产出为空，改用原音频")
            return audio
        return dst.read_bytes()
    except subprocess.TimeoutExpired:
        log.warning("齿音抑制超时（%.0f 秒），改用原音频", _TIMEOUT_SECONDS)
        return audio
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or b"")[:200].decode("utf-8", "replace")
        log.warning("齿音抑制失败，改用原音频：%s", detail)
        return audio
    except Exception as exc:                       # 磁盘满、权限等
        log.warning("齿音抑制异常，改用原音频：%s", exc)
        return audio
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
