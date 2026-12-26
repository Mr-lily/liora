"""裁掉 TTS 合成音频开头的「吸气/气声前导」。

为什么需要：百炼 Qwen TTS 在正式说话前会先发一段 6-10kHz 窄带气声
（实测 24/24 条合成文件都有，时长 30-170ms，比语音低 15-30dB）。
单独听文件几乎听不出来，但手机推流麦克风物理回采后，直播观众听到的
第一声就是这段气声——听感上就是「滋」的一声，随后才进人声。
之前用 equalizer 把 6-8k 压 -6dB 只能让它小声，不能消除。

做法：用 ffmpeg 的 silenceremove 在起点跳过低电平段。
阈值必须够高（-32dB）才能跨过气声平台（气声 rms 约 -52dB），
又不能高到吃掉语音起音（语音 rms 约 -20dB）——中间有 30dB 余量，
所以 -32dB 对整批文件都稳。裁完补 6ms 淡入，避免起点波形台阶爆音。

零新依赖：ffmpeg 已是现有部署依赖（ffprobe/齿音抑制都在用）。
任何失败（找不到 ffmpeg / 超时 / 输出为空）都原样返回，不让后处理成为播报失败的原因。
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
from pathlib import Path

from ..core.config import Settings
from . import settings_store

log = logging.getLogger("ailive.audio")

_TIMEOUT_SECONDS = 15.0


def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


def _effective_threshold(settings: Settings) -> float:
    """返回 silence 阈值（负 dB）。None/0 表示关闭裁切。"""
    raw = settings_store.effective("tts_lead_trim_db", "")
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return float(settings.tts_lead_trim_db)


async def trim_leading_silence(audio: bytes, fmt: str, settings: Settings) -> bytes:
    """裁掉音频开头的气声前导；失败时原样返回。"""
    if not settings.tts_lead_trim:
        return audio
    threshold = _effective_threshold(settings)
    if threshold >= 0:
        return audio
    ffmpeg = ffmpeg_path()
    if not ffmpeg:
        return audio

    ext = {"wav": "wav", "mp3": "mp3", "ogg": "ogg", "m4a": "m4a"}.get(fmt, "mp3")
    filter_chain = (
        f"silenceremove=start_periods=1:start_duration=0:"
        f"start_threshold={threshold:.0f}dB:detection=rms,"
        "afade=t=in:st=0:d=0.006"
    )

    # 为什么 mp3 必须落临时文件、不能用 stdout 管道：
    # LAME 编码会在输出开头留 576 样本（48kHz 下 12ms）的编码器延迟，靠 mp3 头部的
    # Xing/Info 帧里的 delay/padding 字段告诉解码器跳过它。ffmpeg 回填这个头需要 seek，
    # stdout 管道不可 seek，于是这一个字段被丢掉——实测管道产出的 mp3 里 Xing/Info
    # 帧整个不存在（文件大小也小了 768 字节）。播放器读不到 delay，就不跳过那 12ms：
    #   · 裁切刚做的「砍掉前导」被这 12ms 数字静音顶回来，起音重新出现 21.9ms 静音；
    #   · 紧跟其后的能量阶跃从 8.4dB 放大到 50dB，正是手机 AGC 被触发、
    #     观众听到起播「滋」一声的直接原因（实测：管道出 21.31ms/50.0dB，
    #     临时文件出 0.02ms/8.4dB）。
    # wav 没有编码器延迟，管道是安全的，保持原样以省一次落盘。
    use_tempfile = ext != "wav"

    try:
        if use_tempfile:
            with tempfile.TemporaryDirectory(prefix="tts_trim_") as tmpdir:
                src = Path(tmpdir) / f"in.{ext}"
                dst = Path(tmpdir) / f"out.{ext}"
                src.write_bytes(audio)
                cmd = [
                    ffmpeg, "-v", "error", "-y", "-f", ext, "-i", str(src),
                    "-af", filter_chain,
                    "-c:a", "libmp3lame", "-b:a", "256k",
                    "-f", ext, str(dst),
                ]
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                )
                _, err = await asyncio.wait_for(proc.communicate(), timeout=_TIMEOUT_SECONDS)
                if proc.returncode != 0 or not dst.is_file() or dst.stat().st_size == 0:
                    log.warning("气声前导裁切返回异常，使用原音频: %s",
                                err[:200].decode("utf-8", "replace"))
                    return audio
                return dst.read_bytes()
        else:
            cmd = [
                ffmpeg, "-v", "error", "-f", ext, "-i", "pipe:0",
                "-af", filter_chain,
                # 有 filter graph 就不能 stream copy：必须重编码。
                "-c:a", "pcm_s16le",
                "-f", ext, "pipe:1",
            ]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, err = await asyncio.wait_for(proc.communicate(audio), timeout=_TIMEOUT_SECONDS)
            if proc.returncode != 0 or not out:
                log.warning("气声前导裁切返回异常，使用原音频: %s",
                            err[:200].decode("utf-8", "replace"))
                return audio
            return out
    except (OSError, asyncio.TimeoutError) as exc:
        log.warning("气声前导裁切失败，使用原音频: %s", exc)
        return audio
