"""话术预合成：把固定文本提前合成成音频文件，播报时直接下发 URL，播放延迟为零。

界面 的做法：话术是有限且可枚举的，主播主循环话术基本不变，所以整句预合成完全可行。
带 {nickname} 这类变量的话术会在拼接点引入音色/语速跳变，比实时合成更伤自然度，
所以这里只预合成「纯文本、无变量」的话术，其余的仍然走实时合成。
"""

from __future__ import annotations

from .media_url import media_url

import asyncio
import logging
import re
import time
from pathlib import Path

from sqlmodel import Session, select

from ..db.session import engine
from ..models import AudioItem, Role, Script, Voice
from .tts import audio_stamp, degraded_cache_key
from .voice_catalog import instance_default

log = logging.getLogger("ailive.prefetch")

# 预合成串行闸：导入后会后台预合成，用户还可能同时点「预合成」按钮。
# 两个任务并发时各自 load_existing 都看不到对方未提交的记录，合成完各插一条，
# 同一个 (script_id, voice_id) 就会在 audio_items 里留下两份（实测 79 条变 158 条）。
# 排队进来后第二个能看见第一个已提交的记录，直接走 is_fresh 跳过，不再重复插入。
_prefetch_lock = asyncio.Lock()

# 与调度器 rewrite_variables 保持一致：出现这些占位符就不预合成
_VAR_RE = re.compile(r"\{\w+\}")


def has_variables(text: str) -> bool:
    return bool(_VAR_RE.search(text or ""))


def is_prefetchable(script: Script) -> bool:
    """能否整句预合成：有变量就得实时合成，否则变量处念不出来。"""
    return bool(script.text) and not has_variables(script.text)


def voice_for_role(script: Script, anchor_voice: str, assistant_voice: str) -> str:
    """按话术角色挑音色，助播用助播音色，其余用主播音色。"""
    return assistant_voice if script.role == Role.ASSISTANT.value else anchor_voice


def load_existing(session: Session, script_ids: list[int]) -> dict[tuple[int, int], AudioItem]:
    """已有预合成音频，按 (script_id, voice_id) 索引。"""
    if not script_ids:
        return {}
    rows = session.exec(select(AudioItem).where(AudioItem.script_id.in_(script_ids))).all()
    return {(r.script_id, r.voice_id): r for r in rows}


def audio_relpath(audio_dir: Path, key: str, ext: str) -> str:
    return f"{key}.{ext}"


def remove_file_quietly(path: Path) -> bool:
    """删文件，失败只记日志。预合成与清理共用，避免两处各写一遍 try/except。"""
    try:
        if path.is_file():
            path.unlink()
            return True
    except OSError as exc:  # 文件被占用等情况不该打断主流程
        log.warning("删除音频失败 %s: %s", path, exc)
    return False


def _in_use(session: Session, name: str, excluding_id: int | None = None) -> bool:
    """是否有别的 AudioItem 还引用这个文件名。

    两条话术文本相同时缓存键相同、指向同一个 mp3，这时删文件会把另一条也弄哑。
    """
    if not name:
        return False
    rows = session.exec(select(AudioItem).where(AudioItem.url.endswith("/" + name))).all()
    return any(r.id != excluding_id for r in rows)


def purge_orphans(out_dir: Path, keep_days: int = 7, dry_run: bool = True) -> dict:
    """清理不被任何 AudioItem 引用、且已经放了 keep_days 天以上的音频文件。

    为什么不能「不在 AudioItem 里就删」：实时合成（/audio/synthesize）也把文件写进同一个目录，
    但它不建 AudioItem 记录。所以只能按「无引用 + 足够旧」判断——那些实时合成的缓存删掉也无妨，
    下次播到同一句会重新合成；而预合成音频有 AudioItem 引用，永远不会被误删。

    dry_run 默认 True：先报告再让人决定，避免一次误操作清空目录。
    """
    if not out_dir.is_dir():
        return {"scanned": 0, "orphans": 0, "removed": 0, "bytes": 0, "files": []}
    referenced: set[str] = set()
    cutoff = time.time() - max(0, keep_days) * 86400
    scanned = 0
    candidates: list[Path] = []
    total_bytes = 0
    sink = Session(engine)
    try:
        for item in sink.exec(select(AudioItem)).all():
            if item.url:
                referenced.add(item.url.rsplit("/", 1)[-1])
    finally:
        sink.close()
    for path in out_dir.iterdir():
        if not path.is_file() or path.suffix.lower() not in (".mp3", ".wav", ".m4a", ".ogg"):
            continue
        scanned += 1
        if path.name in referenced:
            continue
        try:
            if path.stat().st_mtime > cutoff:
                continue  # 太新，可能是刚合成的实时缓存
        except OSError:
            continue
        candidates.append(path)
        total_bytes += path.stat().st_size
    removed = 0
    if not dry_run:
        for path in candidates:
            if remove_file_quietly(path):
                removed += 1
    return {
        "scanned": scanned,
        "orphans": len(candidates),
        "removed": removed,
        "bytes": total_bytes,
        "files": [p.name for p in candidates[:50]],
    }


def is_usable(out_dir: Path, item: AudioItem | None) -> bool:
    """音频记录存在且文件还在、不是 0 字节（历史上曾产出空 WAV）。"""
    if not item or not item.url:
        return False
    name = item.url.rsplit("/", 1)[-1]
    path = out_dir / name
    return path.is_file() and path.stat().st_size > 0


def is_fresh(out_dir: Path, item: AudioItem | None, text: str, synth_sig: str = "") -> bool:
    """这份音频能不能直接代表当前文本、且是当前合成配置产出的。

    只判 is_usable 是不够的，原因有两个：
    1. 改过话术文本后文件还在、也非 0 字节，但念的是旧内容。「编辑话术」是常见操作，
       改完不重新合成就会出现「界面上是新词、播出来是旧词」。
    2. 换过 TTS 厂商/模型/音色/采样率后，同样的文本+音色算出同一个 cache_key，
       文件仍是上一家厂商的产物。edge 是 24kHz/48kbps、百炼是 48kHz/256kbps，
       不校验指纹就会出现「以为换了接口，实际播的还是旧音频」。
    synth_sig 为空表示调用方不校验指纹（只判文本，用于纯文本比对场景）。
    """
    if not is_usable(out_dir, item):
        return False
    if (item.text or "") != (text or ""):
        return False
    if synth_sig:
        return (item.synth_sig or "") == synth_sig
    return True


async def prefetch_scripts(
    session: Session,
    tts,
    settings,
    scripts: list[Script],
    anchor_voice: Voice | None,
    assistant_voice: Voice | None,
) -> dict:
    """同步预合成一批话术，返回统计。已在库且文件完好的跳过。"""
    from .tts import _estimate_duration_ms  # 避免循环导入

    # 整批串行：并发进来的第二个任务若在第一个提交前 load_existing，
    # 会看不到对方记录而重复插入 audio_items（实测 79 条变 158 条）。
    async with _prefetch_lock:
        return await _prefetch_locked(
            session, tts, settings, scripts, anchor_voice, assistant_voice,
            _estimate_duration_ms,
        )


async def _prefetch_locked(
    session: Session,
    tts,
    settings,
    scripts: list[Script],
    anchor_voice: Voice | None,
    assistant_voice: Voice | None,
    estimate_duration_ms,
) -> dict:
    out_dir = settings.audio_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    existing = load_existing(session, [s.id for s in scripts if s.id])
    sig = tts.synth_signature() if hasattr(tts, "synth_signature") else ""

    created = skipped = failed = variable = 0
    pending: list[tuple] = []
    for sc in scripts:
        if not sc.id:
            skipped += 1
            continue
        if not is_prefetchable(sc):
            # 含变量的话术预合成没有意义，单独计数，不算「跳过」
            variable += 1
            continue
        voice = voice_for_role(sc, anchor_voice or None, assistant_voice or None)
        pid = voice.provider_voice_id if voice else instance_default(settings)
        vid = voice.id if voice else 0
        if is_fresh(out_dir, existing.get((sc.id, vid)), sc.text, sig):
            skipped += 1
            continue
        pending.append((sc, pid, vid))

    # 并发合成：一百多条话术串行要两分多钟，用户点按钮会以为卡死。
    # 限 4 路是给 edge-tts 免费接口留余量，再高容易触发限流。
    sem = asyncio.Semaphore(4)
    lock = asyncio.Lock()
    results: list[tuple] = []

    async def one(sc, pid, vid):
        async with sem:
            stamp = audio_stamp(tts)
            item_start_sig = tts.synth_signature() if hasattr(tts, "synth_signature") else ""
            key = tts.cache_key(sc.text, pid)
            try:
                audio, ext, dur = await tts.synthesize(sc.text, pid)
            except Exception as exc:  # noqa: BLE001
                # 单条失败不能拖垮整批：留着让播报时实时合成兜底
                log.warning("预合成失败 script=%s: %s", sc.id, exc)
                async with lock:
                    results.append((sc, pid, vid, None, None, None, False, item_start_sig, key, stamp))
                return
            # 这一条实际用的指纹，降级到 edge 的会带 degraded 标记。
            # 必须逐条取：整批共用一个 sig 的话，上游 429 期间降级出来的那几句
            # 会被记成主厂商的产物，之后 is_fresh 一直判它有效，那句就永远播
            # edge 音色、也永远不再重试上游。
            item_sig = tts.actual_signature() if hasattr(tts, "actual_signature") else item_start_sig
            async with lock:
                results.append((sc, pid, vid, audio, ext, dur, bool(audio), item_sig, key, stamp))

    await asyncio.gather(*(one(sc, pid, vid) for sc, pid, vid in pending))

    for sc, pid, vid, audio, ext, dur, ok, item_sig, key, stamp in results:
        if not ok or audio_stamp(tts) != stamp:
            failed += 1
            continue
        if item_sig.startswith("degraded:"):
            key = degraded_cache_key(key, item_sig)
        target = out_dir / audio_relpath(out_dir, key, ext)
        target.write_bytes(audio)
        if not dur:
            dur = estimate_duration_ms(audio, ext)

        item = existing.get((sc.id, vid))
        url = media_url(settings.public_base_url, target.name)
        if item:
            # 文本改过之后缓存键也变了，旧 mp3 就成了没人引用的孤儿；这里顺手清掉，
            # 否则 audio/ 目录只增不减（改一次话术留一个文件）。
            old_url = item.url or ""
            old_name = old_url.rsplit("/", 1)[-1]
            if old_name and old_name != target.name:
                old_path = out_dir / old_name
                # 同一次预合成里另一条话术可能刚写入同名文件，删之前确认没有别的记录在用
                if _in_use(session, old_name, excluding_id=item.id):
                    old_path = None
                if old_path is not None:
                    remove_file_quietly(old_path)
            item.text, item.url, item.duration_ms, item.sha256 = sc.text, url, dur, key
            item.synth_sig = item_sig
        else:
            item = AudioItem(
                script_id=sc.id, voice_id=vid, text=sc.text, url=url,
                duration_ms=dur, sha256=key, synth_sig=item_sig,
            )
        session.add(item)
        created += 1

    session.commit()
    log.info("预合成完成: 新合成=%d 跳过=%d 失败=%d 含变量=%d", created, skipped, failed, variable)
    return {"created": created, "skipped": skipped, "failed": failed, "variable": variable}


def lookup(rt_items: dict, script_id: int, voice_id: int) -> AudioItem | None:
    return rt_items.get((script_id, voice_id))
