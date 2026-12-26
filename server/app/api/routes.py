from __future__ import annotations

from ..services.media_url import media_url

import asyncio
import io
import ipaddress
import json
import logging
import socket
import time
import httpx
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Literal
from urllib.parse import parse_qs, urljoin, urlparse

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from jose import JWTError, jwt
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import Session, delete, select, update

from ..services.capture_evidence import reported_meta, stored_source
from ..services import voice_catalog
from ..core.config import Settings, get_settings, jwt_signing_secret
from ..core.security import create_access_token, get_current_user, new_password_record, verify_password
from ..db.session import engine, get_session
from ..models import (
    AppSetting,
    AudioItem,
    BroadcastLog,
    ClientError,
    DanmakuEvent,
    LiveRoom,
    LiveSession,
    LiveTask,
    Role,
    Script,
    TaskStatus,
    TriggerType,
    User,
    Voice,
    UnansweredQuestion,
    WordImportJob,
    utcnow,
)
from ..schemas import (
    ChangePasswordRequest,
    ClientConfig,
    ClientErrorIn,
    ClientErrorOut,
    ClientUpdate,
    DanmakuBatch,
    ExcludedLine,
    GenerateRequest,
    GenerateResponse,
    ImportCommitOut,
    ImportCommitRequest,
    ImportItemPreview,
    ImportPreviewOut,
    LiveRoomCreate,
    RoomRemark,
    RoomPreviewIn,
    RoomPreviewOut,
    LiveRoomOut,
    LiveTaskCreate,
    LiveTaskOut,
    LiveSessionOut,
    LiveTaskUpdate,
    PlaybackLibrary,
    LoginRequest,
    LoginResponse,
    ManualSpeakRequest,
    RewriteRequest,
    RewriteResponse,
    ScriptBulkIn,
    ScriptBulkOut,
    ScriptMove,
    ScriptCreate,
    ScriptOut,
    ScriptUpdate,
    VoiceOut,
    UnansweredReportOut,
    PruneOut,
    PruneItem,
)
from ..services import room_preview
from ..core.security import get_operator
from ..services.release_notes import public_date, public_history
from ..services.commands import hub
from ..services.deps import get_buffer, get_engine, get_llm, get_tts
from ..services.importer import dedupe, parse_document
from ..services.login_throttle import throttle as login_throttle
from ..services.rate_limit import request_client_ip
from ..services.metrics import broadcast_metrics
from ..services.alerts import evaluate_alerts
from ..services.client_errors import error_summary, list_client_errors, record_client_error
from ..services.prefetch import prefetch_scripts
from ..services.playback_receipts import playback_summary, record_played
from ..services.tts import degraded_cache_key, _estimate_duration_ms, write_cached_audio
from ..services import unanswered
from ..services import import_review, settings_store
from ..services import voice_clone as voice_clone_svc
from ..services.room_boundary import ACTIVE_TASK_STATUSES, RoomOccupied, assert_room_free, begin_room_write, room_serial
from ..services import spoken
from ..services.room_boundary import script_rooms, uses_room
from ..models import SpokenRevision
from ..services.voice_clone import probe_reference

log = logging.getLogger("ailive.api")
router = APIRouter(prefix="/api/v1")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
WS_IDLE_TIMEOUT = 120.0


def _configured_public_base() -> str:
    return get_settings().public_base_url.strip().rstrip("/")


def _public_base_from_request(request: Request) -> str:
    # Never derive install/download URLs from a client-controlled Host header.
    return _configured_public_base()


def _room_id_from_share_url(raw: str) -> str:
    """Resolve an operator-supplied room identifier locally; never crawl a platform."""
    try:
        return room_preview.resolve(raw.strip())
    except ValueError:
        raise HTTPException(400, "请输入经授权的直播间编号或可直接解析编号的长链接") from None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _task_out(t: LiveTask) -> LiveTaskOut:
    return LiveTaskOut(
        id=t.id, room_id=t.room_id, name=t.name, status=t.status,
        anchor_voice_id=t.anchor_voice_id, assistant_voice_id=t.assistant_voice_id,
        playback_library=(t.schedule_config or {}).get("_playback_library"),
        schedule_config=t.schedule_config, risk_channel_enabled=False,
        industry=t.industry or "通用",
        created_at=t.created_at, started_at=t.started_at,
    )


def _own_task(tid: int, user: User, session: Session) -> LiveTask:
    t = session.get(LiveTask, tid)
    if not t or t.user_id != user.id:
        raise HTTPException(404, "任务不存在")
    return t


async def _reload_running_tasks(user_id: int, room_id: int | None) -> None:
    """脚本或任务配置变更后，热重载正在运行的任务，不中断播报。"""
    eng = get_engine()
    with Session(engine) as s:
        running = s.exec(select(LiveTask).where(LiveTask.user_id == user_id, LiveTask.status.in_(ACTIVE_TASK_STATUSES))).all()
    for t in running:
        if room_id in script_rooms(t):
            await eng.reload(t)


# ================================================================ 鉴权

@router.post("/auth/login", response_model=LoginResponse)
def login(body: LoginRequest, request: Request, settings: Settings = Depends(get_settings), session: Session = Depends(get_session)):
    # 内部部署也在局域网可达：按「IP + 手机号」限速，避免弱口令被反复试
    client_ip = request_client_ip(request, settings.trusted_proxies) or "unknown"
    key = f"{client_ip}|{body.phone}"
    locked, remain = login_throttle.is_locked(key)
    if locked:
        raise HTTPException(429, f"登录失败次数过多，请 {remain} 秒后再试")
    user = session.exec(select(User).where(User.phone == body.phone)).first()
    if not user or not verify_password(body.password, user.password_salt, user.password_hash):
        login_throttle.record_failure(key)
        raise HTTPException(401, "手机号或密码错误")
    if not user.is_active:
        raise HTTPException(403, "账号已被禁用")
    login_throttle.reset(key)
    tok = create_access_token(user.id, settings)
    return LoginResponse(access_token=tok.access_token, expires_in=tok.expires_in, nickname=user.nickname)


@router.get("/auth/me")
def me(user: User = Depends(get_current_user)):
    return {"id": user.id, "phone": user.phone, "nickname": user.nickname, "is_admin": user.id == 1}


@router.post("/auth/change-password")
def change_password(body: ChangePasswordRequest, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    if not verify_password(body.old_password, user.password_salt, user.password_hash):
        raise HTTPException(400, "原密码错误")
    salt, hashed = new_password_record(body.new_password)
    user.password_salt, user.password_hash = salt, hashed
    session.add(user)
    session.commit()
    return {"ok": True}


# ================================================================ 配置 / 直播间

@router.get("/config", response_model=ClientConfig)
def client_config(settings: Settings = Depends(get_settings)):
    return ClientConfig(
        risk_signature_channel_enabled=False,
        audio_mode=("mock" if settings.tts_provider.strip().lower() == "mock" else "configured"),
        danmaku_batch_window_ms=settings.default_danmaku_batch_window_ms,
        version=settings.version,
    )


CLIENT_UPDATE_MANIFEST = "update.json"


@router.get("/client/latest", response_model=ClientUpdate)
def client_latest(request: Request, response: Response, settings: Settings = Depends(get_settings)):
    """手机端检查更新：读 `data/client/update.json`，指向的 APK 必须真的在。

    **不需要登录**：令牌过期时也必须查得到新版本，否则手机会永远卡在旧版上。
    清单缺失、JSON 坏掉、文件名不合法、安装包不存在——四种情况都返回 `available=False`，
    绝不抛错：查更新失败不该影响正在进行的直播。

    清单格式（`file_name` 只允许目录内纯文件名）::

        {"version_code": 2, "version_name": "0.2.0", "file_name": "app-0.2.0.apk",
         "sha256": "<64 位十六进制>", "notes": "修复……", "force": false}

    `sha256` 必填：客户端下载后要校验，为空则拒绝安装。
    """
    response.headers["Cache-Control"] = "no-store"
    manifest = settings.client_dir / CLIENT_UPDATE_MANIFEST
    if not manifest.is_file():
        return ClientUpdate()
    try:
        raw = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        logging.getLogger("ailive").warning("客户端更新清单读取失败，按无更新处理：%s", error)
        return ClientUpdate()
    if not isinstance(raw, dict):
        logging.getLogger("ailive").warning("客户端更新清单不是 JSON 对象，按无更新处理")
        return ClientUpdate()

    file_name = str(raw.get("file_name") or "").strip()
    try:
        version_code = int(raw.get("version_code") or 0)
    except (TypeError, ValueError):
        version_code = 0
    # 只认目录内的纯文件名：清单被改坏也不该让人去读目录外的东西
    if not file_name or version_code <= 0 or "/" in file_name or "\\" in file_name or file_name.startswith("."):
        logging.getLogger("ailive").warning("客户端更新清单字段不合法，按无更新处理：%r", raw)
        return ClientUpdate()
    apk = settings.client_dir / file_name
    if not apk.is_file():
        logging.getLogger("ailive").warning("更新清单指向的安装包不存在：%s", apk.name)
        return ClientUpdate()

    base = _configured_public_base() or _public_base_from_request(request) or str(request.base_url).rstrip("/")
    return ClientUpdate(
        available=True,
        version_code=version_code,
        version_name=str(raw.get("version_name") or ""),
        download_url=f"{base}/static/client/{file_name}",
        sha256=str(raw.get("sha256") or "").strip().lower(),
        # 大小以磁盘上的真实文件为准，不信清单里写的
        size_bytes=apk.stat().st_size,
        notes=str(raw.get("notes") or ""),
        published_on=public_date(raw.get("published_on")),
        history=public_history(raw, version_code),
        force=bool(raw.get("force") or False),
    )


def _remark_key(room: LiveRoom) -> str:
    return f"room-remark:{room.user_id}:{room.id}"


# live_rooms 没有 AUTOINCREMENT。保留已删除的最大内部编号，避免旧客户端或试点配置指向新房。
_LAST_DELETED_ROOM = "live-room:last-deleted-id"


@router.delete("/live/rooms/{room_pk}")
def delete_room(room_pk: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    begin_room_write(session)
    room = session.get(LiveRoom, room_pk)
    if not room or room.user_id != user.id:
        raise HTTPException(404, "直播间不存在或已删除")
    blockers = []
    for model, label in ((LiveTask, "直播任务"), (Script, "专属话术"),
                         (WordImportJob, "文档导入记录"), (DanmakuEvent, "弹幕记录")):
        if session.exec(select(model.id).where(model.room_id == room_pk).limit(1)).first() is not None:
            blockers.append(label)
    if blockers:
        message = "此直播间仍有关联的" + "、".join(blockers) + "，无法删除。"
        if "专属话术" in blockers:
            message += "可在话术库将专属话术移到其他直播间。"
        raise HTTPException(409, message)
    last = session.get(AppSetting, _LAST_DELETED_ROOM)
    if last is None or room_pk > int(last.value):
        session.merge(AppSetting(key=_LAST_DELETED_ROOM, value=str(room_pk)))
    session.exec(delete(AppSetting).where(AppSetting.key == _remark_key(room)))
    session.delete(room)
    session.commit()
    return {"ok": True, "id": room_pk}


@router.patch("/live/rooms/{room_pk}/remark", response_model=LiveRoomOut)
def change_room_remark(room_pk: int, body: RoomRemark, user: User = Depends(get_current_user),
                       session: Session = Depends(get_session)):
    begin_room_write(session)
    room = session.get(LiveRoom, room_pk)
    if not room or room.user_id != user.id:
        raise HTTPException(404, "直播间不存在")
    key, value = _remark_key(room), body.remark.strip()
    result = LiveRoomOut(**room.model_dump(), remark=value)
    if value:
        stmt = sqlite_insert(AppSetting).values(key=key, value=value, updated_at=utcnow())
        session.execute(stmt.on_conflict_do_update(
            index_elements=["key"], set_={"value": value, "updated_at": stmt.excluded.updated_at},
        ))
    else:
        session.exec(delete(AppSetting).where(AppSetting.key == key))
    session.commit()
    return result


def _save_or_fill_room(session: Session, user_id: int, rid: str, title: str, anchor_name: str,
                       remark: str = "") -> LiveRoomOut:
    """两条建房路径共用：新记录写入全部字段；已有记录只补空字段，不覆盖非空值。

    SQLite 在查询前串行化登记和删除。历史重复记录按最小 id 取第一条，不自动合并删除。
    """
    rid = (rid or "").strip()
    if not room_preview.valid_id(rid):
        raise HTTPException(400, "直播间编号不能为空")
    if len(rid) > 64:
        raise HTTPException(400, "直播间编号不能超过六十四个字符")
    safe_title = (title or "").strip()[:64]
    safe_anchor = (anchor_name or "").strip()[:64]
    canonical_url = ""
    begin_room_write(session)
    row = session.exec(
        select(LiveRoom)
        .where(LiveRoom.room_id == rid, LiveRoom.user_id == user_id)
        .order_by(LiveRoom.id.asc())
    ).first()
    try:
        changed = False
        if row is None:
            last = session.get(AppSetting, _LAST_DELETED_ROOM)
            next_id = None
            if last:
                top = session.exec(select(LiveRoom.id).order_by(LiveRoom.id.desc()).limit(1)).first()
                next_id = max(top or 0, int(last.value)) + 1
            row = LiveRoom(
                id=next_id,
                user_id=user_id,
                room_id=rid,
                share_url=canonical_url,
                title=safe_title,
                anchor_name=safe_anchor,
            )
            session.add(row)
            session.flush()
            changed = True
        key = _remark_key(row)
        saved = session.get(AppSetting, key)
        note = saved.value if saved else remark.strip()
        if note and not saved:
            session.add(AppSetting(key=key, value=note))
            changed = True
        if canonical_url and not (row.share_url or "").strip():
            row.share_url = canonical_url
            changed = True
        if not (row.title or "").strip() and safe_title:
            row.title = safe_title
            changed = True
        if not (row.anchor_name or "").strip() and safe_anchor:
            row.anchor_name = safe_anchor
            changed = True
        if changed:
            session.add(row)
        session.commit()
        session.refresh(row)
        return LiveRoomOut(**row.model_dump(), remark=note)
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        session.rollback()
        log.exception("保存直播间失败 user=%s room_id=%s", user_id, rid)
        raise HTTPException(500, "保存直播间失败，请稍后重试")


@router.post("/live/rooms/preview", response_model=RoomPreviewOut)
async def preview_room(body: RoomPreviewIn, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """Read-only: no LiveRoom insert/update, task, collector or account change."""
    rid = _room_id_from_share_url(body.input)
    row = session.exec(select(LiveRoom).where(LiveRoom.user_id == user.id, LiveRoom.room_id == rid)
                       .order_by(LiveRoom.id.asc())).first()
    title = (row.title or "").strip() if row else ""
    anchor = (row.anchor_name or "").strip() if row else ""
    return RoomPreviewOut(room_id=rid, title=title, anchor_name=anchor)


@router.post("/live/rooms", response_model=LiveRoomOut)
async def create_room(body: LiveRoomCreate, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    rid = _room_id_from_share_url(body.share_url)
    return _save_or_fill_room(session, user.id, rid, body.title, body.anchor_name, body.remark)


@router.post("/live/rooms/manual", response_model=LiveRoomOut)
def create_room_manual(
    room_id: str = Query(..., min_length=1, max_length=64),
    title: str = "",
    anchor_name: str = Query("", max_length=64),
    body: RoomRemark | None = None,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """手动输入直播间编号（含带点编号 / 旧调用只传 room_id），保留 Query 契约。"""
    return _save_or_fill_room(session, user.id, room_id, title, anchor_name, body.remark if body else "")


@router.get("/live/rooms", response_model=list[LiveRoomOut])
def list_rooms(user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    rows = session.exec(select(LiveRoom).where(LiveRoom.user_id == user.id)).all()
    notes = {s.key: s.value for s in session.exec(
        select(AppSetting).where(AppSetting.key.startswith(f"room-remark:{user.id}:"))
    )}
    return [LiveRoomOut(**r.model_dump(), remark=notes.get(_remark_key(r), "")) for r in rows]


# ================================================================ 音色

_voice_seed_lock = Lock()


def _catalog_rows(session: Session, settings: Settings):
    specs = voice_catalog.options(settings)
    # The deployment runs a single serving process per database. Existing
    # row IDs are task foreign keys: update the historical fake entries only.
    with _voice_seed_lock:
        rows = list(session.exec(select(Voice).where(Voice.user_id == 0).order_by(Voice.id)).all())
        dirty = False
        for v, old in zip(rows, voice_catalog.EDGE):
            if (v.name in {"甜美小娜", "沉稳大叔", "活力少女"} or not v.provider_voice_id
                    or v.provider_voice_id.startswith(("zh_female_", "zh_male_"))):
                v.name, v.provider_voice_id, v.category = old.name, old.pid, old.category
                session.add(v)
                dirty = True
        by_pid = {}
        for v in rows:
            by_pid.setdefault(v.provider_voice_id, v)
        for spec in (*voice_catalog.EDGE, *specs):
            if spec.pid not in by_pid:
                v = Voice(user_id=0, name=spec.name, provider_voice_id=spec.pid, category=spec.category)
                session.add(v)
                by_pid[spec.pid] = v
                dirty = True
        if dirty:
            session.commit()
        return [(spec, by_pid[spec.pid]) for spec in specs]


@router.get("/voice/list", response_model=list[VoiceOut])
def voice_list(user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    s = get_settings()
    rows = _catalog_rows(session, s)
    current = voice_catalog.instance_default(s)
    rows.sort(key=lambda row: row[0].pid != current)
    result = [VoiceOut(id=v.id, name=p.label, provider_voice_id=p.pid, category=p.category,
                       group=p.group, model=p.model, is_cloned=False, status="ready") for p, v in rows]
    for v in session.exec(select(Voice).where(Voice.user_id == user.id).order_by(Voice.id)).all():
        out = VoiceOut(**v.model_dump())
        if v.is_cloned and out.status == "ready" and not voice_catalog.compatible_clone(s, v.provider_voice_id):
            out.status = "unavailable"
        result.append(out)
    return result


def _usable_voice(session: Session, vid: int | None, user_id: int) -> Voice | None:
    if not vid:
        return None
    v = session.get(Voice, vid)
    if not v or v.user_id not in (0, user_id):
        raise HTTPException(404, "音色不存在")
    if v.status != "ready" or (v.is_cloned and not voice_catalog.compatible_clone(get_settings(), v.provider_voice_id)):
        raise HTTPException(409, "音色尚未就绪，或不支持当前服务端模型")
    if (not v.is_cloned and v.user_id == 0 and v.provider_voice_id in
            voice_catalog.SHARED_IDS | voice_catalog.FLASH_ONLY_IDS and v.provider_voice_id not in
            {p.pid for p in voice_catalog.options(get_settings())}):
        raise HTTPException(409, "当前模型或区域不支持这个音色，请重新选择")
    return v


@router.post("/voice/clone", response_model=VoiceOut)
async def voice_clone(
    name: str = Query(..., min_length=1, max_length=40),
    file: UploadFile | None = File(default=None),
    audio_url: str | None = Query(default=None),
    language_hints: str | None = Query(default="zh"),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """真调百炼创建复刻音色（P-03）。

    兼容旧调用方：只传 ``name`` + ``audio_url`` 仍可用；新的内部路径用
    ``file`` 上传本地音频（内网没有公网地址，Data URI 由服务层生成）。
    厂商拒绝或凭据缺失时**明确报错、不写假记录**——原先那条 ``clone-xxxxxxxx``
    假 ID 正是「克隆显示成功、播出仍是默认音色」的根源。
    """
    name = name.strip()
    if not name:
        raise HTTPException(422, "音色名称不能为空")

    audio_bytes: bytes | None = None
    filename = file.filename if file else ""
    if file is not None:
        audio_bytes = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(audio_bytes) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"参考音频过大（上限 {MAX_UPLOAD_BYTES // 1024 // 1024} MB）")
        if not audio_bytes:
            raise HTTPException(422, "上传的参考音频为空")
        suffix = (filename or "").lower().rsplit(".", 1)[-1]
        if suffix not in ("wav", "mp3", "m4a", "mp4"):
            raise HTTPException(422, "参考音频仅支持 WAV / MP3 / M4A")
    elif not (audio_url or "").strip():
        raise HTTPException(422, "请上传参考音频（file）或提供公网地址（audio_url）")

    hints = [h.strip() for h in (language_hints or "").split(",") if h.strip()][:1] or ["zh"]

    probe = probe_reference(audio_bytes, filename) if audio_bytes else {}
    if probe and (probe.get("sample_rate", 0) < 16000 or probe.get("duration", 99) > 60):
        raise HTTPException(
            422,
            f"参考音频不合要求（采样率 ≥16kHz、时长 ≤60 秒；实测 {probe})",
        )

    settings = get_settings()
    try:
        provider_voice_id = await voice_clone_svc.create_voice(
            settings,
            audio=audio_bytes,
            filename=filename or "sample.wav",
            audio_url=(audio_url or "").strip() or None,
            language_hints=hints,
        )
    except voice_clone_svc.VoiceCloneError as exc:
        log.warning("音色复刻创建失败 user=%s name=%s: %s", user.id, name, exc)
        raise HTTPException(502, f"音色复刻失败：{exc}") from exc

    v = Voice(
        user_id=user.id,
        name=name,
        provider_voice_id=provider_voice_id,
        category="premium",
        is_cloned=True,
        status="pending",  # 厂商创建后处于 DEPLOYING，要 refresh 才能转 ready
    )
    session.add(v)
    session.commit()
    session.refresh(v)
    return VoiceOut(id=v.id, name=v.name, provider_voice_id=v.provider_voice_id,
                    category=v.category, is_cloned=v.is_cloned, status=v.status)


@router.post("/voice/{vid}/refresh", response_model=VoiceOut)
async def voice_refresh(vid: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """向百炼查询克隆音色审核状态并更新本地记录。"""
    v = session.get(Voice, vid)
    if not v or v.user_id != user.id or not v.is_cloned:
        raise HTTPException(404, "克隆音色不存在")
    try:
        status = await voice_clone_svc.query_voice(get_settings(), v.provider_voice_id)
    except voice_clone_svc.VoiceCloneError as exc:
        raise HTTPException(502, f"查询音色状态失败：{exc}") from exc
    v.status = status
    session.add(v)
    session.commit()
    session.refresh(v)
    return VoiceOut(id=v.id, name=v.name, provider_voice_id=v.provider_voice_id,
                    category=v.category, is_cloned=v.is_cloned, status=v.status)


@router.delete("/voice/{vid}")
async def voice_delete(vid: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    v = session.get(Voice, vid)
    if not v or v.user_id != user.id:
        raise HTTPException(404, "音色不存在（预置音色不可删除）")
    # 克隆音色同步删厂商侧，避免云端残留继续计费/占配额；失败也删本地，日志留痕。
    if v.is_cloned and v.provider_voice_id:
        await voice_clone_svc.delete_voice(get_settings(), v.provider_voice_id)
    session.delete(v)
    session.commit()
    return {"ok": True}


def _task_voices(session: Session, user_id: int, room_id: int | None) -> tuple[Voice | None, Voice | None]:
    """取该房间任务配置的主播/助播音色，没配就用预置的第一个。"""
    q = select(LiveTask).where(LiveTask.user_id == user_id)
    if room_id:
        q = q.where(LiveTask.room_id == room_id)
    task = session.exec(q).first()
    anchor = session.get(Voice, task.anchor_voice_id) if task and task.anchor_voice_id else None
    assistant = session.get(Voice, task.assistant_voice_id) if task and task.assistant_voice_id else None
    anchor = anchor if anchor and anchor.user_id in (0, user_id) and anchor.status == "ready" else None
    assistant = assistant if assistant and assistant.user_id in (0, user_id) and assistant.status == "ready" else None
    rows = session.exec(select(Voice).where(Voice.user_id == 0).order_by(Voice.id)).all()
    anchor = anchor or (rows[0] if rows else None)
    assistant = assistant or (rows[1] if len(rows) > 1 else anchor)
    return anchor, assistant


async def _prefetch_for(user_id: int, room_id: int | None, scripts: list[Script]) -> dict:
    """保存话术后就地预合成，播报时直接播放本地音频。"""
    targets = [x for x in scripts if x.id]
    if not targets:
        return {"created": 0, "skipped": 0, "failed": 0}
    with Session(engine) as s:
        anchor, assistant = _task_voices(s, user_id, room_id)
        return await prefetch_scripts(s, get_tts(), get_settings(), targets, anchor, assistant)


_prefetch_tasks: set[asyncio.Task] = set()


def _prefetch_in_background(user_id: int, room_id: int | None, scripts: list[Script]) -> None:
    """话术保存后异步预合成。

    合成一条要一秒多，放在请求里会让「导入 20 条」卡二十多秒；
    丢到后台跑，保存立即返回，播报时能命中就命中，没赶上就实时合成。
    """
    if not [x for x in scripts if x.id]:
        return

    async def _run() -> None:
        try:
            await _prefetch_for(user_id, room_id, scripts)
        except Exception:  # noqa: BLE001
            log.exception("后台预合成失败 user=%s room=%s", user_id, room_id)

    task = asyncio.create_task(_run())
    _prefetch_tasks.add(task)
    task.add_done_callback(_prefetch_tasks.discard)


# ================================================================ 脚本

def _check_script_room(session: Session, uid: int, room_id: int | None, *, dry_run: bool = False) -> None:
    if room_id is not None:
        if not dry_run:
            begin_room_write(session)
        room = session.get(LiveRoom, room_id)
        if not room or room.user_id != uid:
            raise HTTPException(404, "直播间不存在")


@router.post("/scripts/move", response_model=dict)
def move_scripts(body: ScriptMove, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """只改归属。按页面看到的原分类做条件更新，任一条冲突则整批撤销。"""
    uid, target = user.id, body.room_id
    _check_script_room(session, uid, target)
    groups: dict[int | None, list[int]] = {}
    if len({item.id for item in body.items}) != len(body.items):
        raise HTTPException(400, "请勿重复选择话术")
    for item in body.items:
        if item.room_id == target:
            raise HTTPException(400, "请仅选择需要移动的话术")
        groups.setdefault(item.room_id, []).append(item.id)

    # SQLite 首次 UPDATE 取得写锁，再在同一事务核对占用，避免与开播交错提交。
    for source, ids in groups.items():
        result = session.execute(update(Script).where(
            Script.user_id == uid, Script.id.in_(ids), Script.room_id == source,
        ).values(room_id=target).execution_options(synchronize_session=False))
        if result.rowcount != len(ids):
            session.rollback()
            raise HTTPException(409, "话术已删除或归属已变，请刷新后重新选择")
    affected = set(groups) | {target}
    busy = select(LiveTask).where(LiveTask.user_id == uid, LiveTask.status.in_(ACTIVE_TASK_STATUSES))
    if any(None in affected or any(uses_room(t, rid) for rid in affected) for t in session.exec(busy)):
        session.rollback()
        raise HTTPException(409, "相关直播间正在播报或暂停，请结束任务后再移动话术")
    session.commit()
    return {"moved": len(body.items)}


@router.post("/scripts", response_model=ScriptOut)
async def create_script(body: ScriptCreate, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    _check_script_room(session, user.id, body.room_id)
    sc = Script(user_id=user.id, **body.model_dump())
    session.add(sc)
    session.commit()
    session.refresh(sc)
    _prefetch_in_background(user.id, sc.room_id, [sc])
    await _reload_running_tasks(user.id, sc.room_id)
    return ScriptOut(**sc.model_dump())


@router.get("/scripts", response_model=list[ScriptOut])
def list_scripts(room_id: int | None = None, role: str | None = None, trigger: str | None = None, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    q = select(Script).where(Script.user_id == user.id)
    if room_id:
        q = q.where((Script.room_id == room_id) | (Script.room_id == None))  # noqa: E711
    if role:
        q = q.where(Script.role == role)
    if trigger:
        q = q.where(Script.trigger == trigger)
    return [ScriptOut(**s.model_dump()) for s in session.exec(q).all()]


@router.patch("/scripts/{sid}", response_model=ScriptOut)
async def update_script(sid: int, body: ScriptUpdate, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    sc = session.get(Script, sid)
    if not sc or sc.user_id != user.id:
        raise HTTPException(404, "脚本不存在")
    changed = body.model_dump(exclude_unset=True)
    if "text" in changed and changed["text"] != sc.text:
        session.exec(delete(SpokenRevision).where(SpokenRevision.script_id == sid))
    for k, v in changed.items():
        setattr(sc, k, v)
    session.add(sc)
    session.commit()
    session.refresh(sc)
    if "text" in changed:
        # 正文改了，旧音频作废，重新合成
        session.exec(delete(AudioItem).where(AudioItem.script_id == sc.id))
        session.commit()
        _prefetch_in_background(user.id, sc.room_id, [sc])
    await _reload_running_tasks(user.id, sc.room_id)
    return ScriptOut(**sc.model_dump())


@router.delete("/scripts/{sid}")
async def delete_script(sid: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    sc = session.get(Script, sid)
    if not sc or sc.user_id != user.id:
        raise HTTPException(404, "脚本不存在")
    room_id, uid = sc.room_id, sc.user_id
    session.exec(delete(AudioItem).where(AudioItem.script_id == sc.id))
    session.exec(delete(SpokenRevision).where(SpokenRevision.script_id == sid))
    session.delete(sc)
    session.commit()
    await _reload_running_tasks(uid, room_id)
    return {"ok": True}


_BULK_ACTIONS = {"enable", "disable", "delete", "trigger", "priority", "role"}


@router.post("/scripts/bulk", response_model=ScriptBulkOut)
async def bulk_scripts(body: ScriptBulkIn, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """批量启用/停用/删除/改触发/改优先级/改角色。

    三条约束决定了这里的写法：

    1. 只认 body.ids。前端把「当前筛选下的可见行」展开成 id 传过来，服务端不按
       筛选条件重新查一遍——否则用户在「关键词」筛选下点删除，会把该用户全部关键词
       话术删掉，而界面上只勾了几条。
    2. 单条失败不中断整批。一条的 role 值非法不该让另外 49 条白等，失败明细逐条回给前端。
    3. 改 text 之外不动音频；改 trigger/priority/role 不需要重新合成，也不该清音频
       （清了要重排几十秒的队，而播出来的字节完全一样）。
    """
    if body.action not in _BULK_ACTIONS:
        raise HTTPException(400, f"不支持的批量操作：{body.action}")
    if body.action == "trigger":
        allowed = {t.value for t in TriggerType}
        if not body.trigger or body.trigger not in allowed:
            raise HTTPException(400, f"触发类型非法：{body.trigger}")
    if body.action == "role":
        allowed = {r.value for r in Role}
        if not body.role or body.role not in allowed:
            raise HTTPException(400, f"角色非法：{body.role}")
    if body.action == "priority" and body.priority is None:
        raise HTTPException(400, "批量改优先级需要 priority")

    # 一次查全，避免 500 次 get()；顺手记下受影响的房间，最后统一热重载
    ids = list(dict.fromkeys(body.ids))  # 去重保序：前端全选时可能重复传同一个 id
    rows = list(session.exec(select(Script).where(Script.user_id == user.id, Script.id.in_(ids))).all())
    by_id = {s.id: s for s in rows}
    missing = [i for i in ids if i not in by_id]

    affected_rooms: set[int | None] = set()
    ok = 0
    failed: list[dict] = []

    for sid in ids:
        sc = by_id.get(sid)
        if not sc:
            continue  # 已在 missing 里
        try:
            if body.action == "delete":
                session.exec(delete(AudioItem).where(AudioItem.script_id == sid))
                session.exec(delete(SpokenRevision).where(SpokenRevision.script_id == sid))
                session.delete(sc)
            elif body.action == "enable":
                sc.enabled = True
                session.add(sc)
            elif body.action == "disable":
                sc.enabled = False
                session.add(sc)
            elif body.action == "trigger":
                sc.trigger = body.trigger
                session.add(sc)
            elif body.action == "priority":
                sc.priority = body.priority
                session.add(sc)
            elif body.action == "role":
                sc.role = body.role
                session.add(sc)
            affected_rooms.add(sc.room_id)
            ok += 1
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            log.warning("批量操作失败 action=%s sid=%s: %s", body.action, sid, exc)
            failed.append({"id": sid, "reason": str(exc) or exc.__class__.__name__})

    # 只提交一次：批量删除 50 条要发 50 条 DELETE，逐条 commit 在高延迟磁盘上会明显变慢，
    # 而这一批本来就是用户点一次就要么全成要么全不成的语义。
    try:
        session.commit()
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        log.exception("批量提交失败 action=%s", body.action)
        raise HTTPException(500, f"批量{body.action}提交失败：{exc}") from exc

    for rid in affected_rooms:
        await _reload_running_tasks(user.id, rid)

    total = len(ids)
    log.info(
        "批量%s：请求 %s 条，成功 %s，失败 %s，不存在 %s",
        body.action, total, ok, len(failed), len(missing),
    )
    return ScriptBulkOut(ok=ok, action=body.action, failed=failed, missing=missing)


# ---------------------------------------------------------------- 话术导入

MAX_UPLOAD_BYTES = 8 * 1024 * 1024


def _existing_texts(session: Session, user_id: int, room_id: int | None) -> set[str]:
    """同用户（同房间或全局）已存在的话术文本，用于导入去重。"""
    q = select(Script).where(Script.user_id == user_id)
    if room_id:
        q = q.where((Script.room_id == room_id) | (Script.room_id == None))  # noqa: E711
    return {s.text.strip() for s in session.exec(q).all()}


@router.post("/scripts/import/preview", response_model=ImportPreviewOut)
async def import_preview(
    file: UploadFile = File(...),
    ai_review: bool = Query(default=False),
    room_id: int | None = Query(default=None),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """上传文档 → 解析出候选话术（不落库），供前端预览勾选。"""
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if not raw:
        raise HTTPException(400, "文件为空")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"文件过大（上限 {MAX_UPLOAD_BYTES // 1024 // 1024} MB）")

    try:
        result = await asyncio.to_thread(import_review.parse_preview, file.filename or "upload.txt", raw)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    items, dup_in_file = dedupe(result.items)
    items, ai_status = await import_review.filter_preview(result, items, ai_review)
    exists = _existing_texts(session, user.id, room_id)
    already = sum(1 for it in items if it.text in exists)

    return ImportPreviewOut(
        ai_status=ai_status,
        existing_indices=[i for i, it in enumerate(items[:1000]) if it.text in exists],
        filename=file.filename or "",
        fmt=result.fmt,
        total_lines=result.total_lines,
        parsed=len(items),
        duplicates_in_file=dup_in_file,
        already_exists=already,
        items=[
            ImportItemPreview(text=it.text, role=it.role, trigger=it.trigger, keywords=it.keywords, priority=it.priority)
            for it in items[:1000]
        ],
        warnings=result.warnings + ([f"仅预览前 1000 条，共 {len(items)} 条"] if len(items) > 1000 else []),
        excluded=[ExcludedLine(text=e.text, reason=e.reason, verdict=e.verdict) for e in result.excluded],
        stats=result.stats,
        layout=result.layout,
    )


@router.post("/scripts/import/commit", response_model=ImportCommitOut)
async def import_commit(
    body: ImportCommitRequest,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """把预览里勾选的条目写库；已存在的同文本自动跳过。"""
    _check_script_room(session, user.id, body.room_id)
    exists = _existing_texts(session, user.id, body.room_id)
    added: list[Script] = []
    skipped_existing = skipped_invalid = 0
    roles = {r.value for r in Role}
    triggers = {t.value for t in TriggerType}

    for it in body.items:
        text = (it.text or "").strip()
        if not (1 <= len(text) <= 300) or any(import_review.suspect(s) for s in [text, *it.keywords]):
            skipped_invalid += 1
            continue
        if text in exists:
            skipped_existing += 1
            continue
        role = it.role if it.role in roles else body.default_role
        trigger = it.trigger if it.trigger in triggers else body.default_trigger
        if trigger == TriggerType.KEYWORD.value and not it.keywords:
            trigger = TriggerType.ALWAYS.value
        added.append(Script(
            user_id=user.id,
            room_id=body.room_id,
            role=role if role in roles else Role.ANCHOR.value,
            trigger=trigger,
            keywords=list(it.keywords or []),
            text=text,
            variables=[],
            priority=int(it.priority or 0),
            enabled=True,
        ))
        exists.add(text)
    session.add_all(added)
    session.flush()
    ids = [s.id for s in added]
    session.commit()
    if added:
        _prefetch_in_background(user.id, body.room_id, added)
        await _reload_running_tasks(user.id, body.room_id)
    return ImportCommitOut(created=len(ids), created_ids=ids, skipped_existing=skipped_existing, skipped_invalid=skipped_invalid)


@router.post("/scripts/spoken/preview", response_model=spoken.Preview)
async def spoken_preview(body: spoken.Request, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    return await spoken.preview(session, user.id, body)


@router.post("/scripts/spoken/apply", response_model=spoken.Receipt)
async def spoken_apply(body: spoken.Apply, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    changed = spoken.apply(session, user.id, body)
    if changed:
        _prefetch_in_background(user.id, changed[0].room_id, changed)
    return spoken.Receipt(changed=len(changed))


def _doc_fragments(result, data: bytes) -> set[str]:
    """这份文档里出现过的所有文字片段（段落 + 表格单元格）。

    用来回答「这条库里的条目到底是不是从这份文档来的」：只在本文档里出现过的
    条目才算本文档导入的产物，用户自己手写的话术一个字都不在这份文档里，
    永远不会被清理接口碰到。
    """
    frags: set[str] = {e.text.strip() for e in result.excluded if e.text.strip()}
    for it in result.items:
        frags.add(it.text.strip())
    try:
        from docx import Document  # type: ignore

        doc = Document(io.BytesIO(data))
        for p in doc.paragraphs:
            if p.text.strip():
                frags.add(p.text.strip())
        for t in doc.tables:
            for row in t.rows:
                for cell in row.cells:
                    for seg in (cell.text or "").split("\n"):
                        if seg.strip():
                            frags.add(seg.strip())
    except Exception:  # noqa: BLE001  非 docx 就走上面两份集合
        pass
    return {f for f in frags if len(f) >= 2}


@router.post("/scripts/import/reimport", response_model=PruneOut)
async def import_reimport(
    file: UploadFile = File(...),
    room_id: int | None = Query(default=None),
    dry_run: bool = Query(default=True),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """用这份文档的最新解析结果，替换它此前导入的全部条目。

    为什么需要它：老解析器把同一份话术稿按行、按表格单元格拆碎，导 30 条正文
    进来 121 条 —— 章节名、表头、「【使用时机】」各占一条，一条正文被切成好几截。
    规则修好以后重导只会**新增**正确的 30 条，旧的 121 条原样留着，直播时同一段
    话会被拆成几条反复念。

    所以这里的语义是「替换」而不是「追加」：
    - 认得出是本文档来的旧条目（文本出现在这份文档原文里）→ 全删，包括那些
      碰巧跟新正文一模一样的（重导会重建，不会丢内容）；
    - 文档里根本没有的条目（手写的、别的稿子来的）→ 一个字都不碰；
    - 随后把这 30 条正文一次性写进去。

    默认 dry_run，先回「将删 N 条 / 将增 M 条」的清单，确认了再落库。
    """
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "文件为空")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"文件过大（上限 {MAX_UPLOAD_BYTES // 1024 // 1024} MB）")

    result = parse_document(file.filename or "upload.txt", raw)
    good_items, _ = dedupe(result.items)
    good_items = [it for it in good_items if it.text.strip()]
    frags = _doc_fragments(result, raw)

    # 重导会删除旧行，只能替换当前分类。通用与各房专属必须分开。
    _check_script_room(session, user.id, room_id, dry_run=dry_run)
    q = select(Script).where(Script.user_id == user.id, Script.room_id == room_id)
    rows = list(session.exec(q).all())

    doomed: list[dict] = []
    for s in rows:
        text = (s.text or "").strip()
        if not text:
            continue
        # 命中条件：这条的文本能在本文档原文里找到（含「它是一整段的一部分」）
        origin = text in frags or any(text in f for f in frags if len(f) > len(text))
        if not origin:
            continue
        doomed.append({"id": s.id, "text": text, "reason": "本文档旧版解析的产物，将由新解析结果替换"})

    if dry_run:
        return PruneOut(
            dry_run=True,
            total=len(doomed),
            will_create=len(good_items),
            items=[PruneItem(**d) for d in doomed[:200]],
        )

    deleted = 0
    for d in doomed:
        sid = d["id"]
        session.exec(delete(AudioItem).where(AudioItem.script_id == sid))
        sc = session.get(Script, sid, populate_existing=True)
        if not sc or sc.user_id != user.id or sc.room_id != room_id or sc.text.strip() != d["text"]:
            session.rollback()
            raise HTTPException(409, "话术已变更，请重新检查文档")
        session.exec(delete(SpokenRevision).where(SpokenRevision.script_id == sid))
        session.delete(sc)
        deleted += 1

    # 本分类原有的正文需要重建，不能因另一个分类存在同文而丢失。
    exists = _existing_texts(session, user.id, room_id) - {d["text"] for d in doomed}
    created = 0
    for it in good_items:
        text = it.text.strip()[:300]
        if not text or text in exists:
            continue
        role = it.role if it.role in (Role.ANCHOR.value, Role.ASSISTANT.value) else Role.ANCHOR.value
        trigger = it.trigger if it.trigger in {t.value for t in TriggerType} else TriggerType.ALWAYS.value
        keywords = [k for k in (it.keywords or []) if k][:10]
        if trigger == TriggerType.KEYWORD.value and not keywords:
            trigger = TriggerType.ALWAYS.value
        session.add(
            Script(
                user_id=user.id,
                room_id=room_id,
                role=role,
                trigger=trigger,
                keywords=keywords,
                text=text,
                variables=[],
                priority=max(-999, min(999, it.priority or 0)),
                enabled=True,
            )
        )
        exists.add(text)
        created += 1

    session.commit()
    if created:
        fresh = session.exec(
            select(Script).where(Script.user_id == user.id, Script.room_id == room_id).order_by(Script.id.desc()).limit(created)
        ).all()
        _prefetch_in_background(user.id, room_id, list(fresh))
    await _reload_running_tasks(user.id, room_id)
    log.info("重跑导入：本文档旧条目 %s 条，已删 %s 条，新增 %s 条", len(doomed), deleted, created)
    return PruneOut(
        dry_run=False,
        total=len(doomed),
        deleted=deleted,
        created=created,
        items=[PruneItem(**d) for d in doomed[:200]],
    )


# ================================================================ 任务

@router.post("/live/tasks", response_model=LiveTaskOut)
def create_task(body: LiveTaskCreate, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    begin_room_write(session)
    room = session.get(LiveRoom, body.room_id)
    if not room or room.user_id != user.id:
        raise HTTPException(404, "直播间不存在")
    if body.risk_channel_enabled:
        raise HTTPException(403, "自建版仅支持手动或经授权的事件接口")
    _usable_voice(session, body.anchor_voice_id, user.id)
    _usable_voice(session, body.assistant_voice_id, user.id)
    t = LiveTask(
        user_id=user.id,
        room_id=body.room_id,
        name=body.name,
        anchor_voice_id=body.anchor_voice_id,
        assistant_voice_id=body.assistant_voice_id,
        schedule_config=body.schedule_config.model_dump(),
        risk_channel_enabled=False,
        industry=body.industry,
    )
    session.add(t)
    session.commit()
    session.refresh(t)
    return _task_out(t)


@router.get("/live/tasks", response_model=list[LiveTaskOut])
def list_tasks(user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    return [_task_out(t) for t in session.exec(select(LiveTask).where(LiveTask.user_id == user.id)).all()]


@router.get("/live/tasks/{tid}", response_model=LiveTaskOut)
def get_task(tid: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    return _task_out(_own_task(tid, user, session))


@router.patch("/live/tasks/{tid}", response_model=LiveTaskOut)
async def update_task(tid: int, body: LiveTaskUpdate, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    t = _own_task(tid, user, session)
    if body.anchor_voice_id != t.anchor_voice_id:
        _usable_voice(session, body.anchor_voice_id, user.id)
    if body.assistant_voice_id != t.assistant_voice_id:
        _usable_voice(session, body.assistant_voice_id, user.id)
    source_before = (t.schedule_config or {}).get("danmaku_source")
    for k, v in body.model_dump(exclude_unset=True).items():
        if k == "schedule_config":
            if v is None:
                continue
            # 合并而不是整体替换：请求方只传要改的字段时，未出现的字段不能被悄悄重置成默认值
            merged = dict(t.schedule_config or {})
            merged.update({sk: sv for sk, sv in v.items() if sv is not None})
            t.schedule_config = merged
        else:
            setattr(t, k, v)
    session.add(t)
    session.commit()
    session.refresh(t)
    source_after = (t.schedule_config or {}).get("danmaku_source")
    engine = get_engine()
    # 暂停期间 runtime 仍存在：同样要热重载配置（保留播报进度），否则改弹幕来源后继续播报仍按旧来源统计/应用。
    if engine.is_running(t.id):
        await engine.reload(t)

    def _effective_source(raw: str | None) -> str:
        value = (raw or "").strip().lower()
        if value:
            return value
        # 任务级留空跟随全局 DANMAKU_SOURCE，不能直接当成 manual，否则全局 authorized_push 时改空会误停采集。
        return (get_settings().danmaku_source or "manual").strip().lower() or "manual"

    before_effective = _effective_source(source_before)
    after_effective = _effective_source(source_after)
    stopped_generation: int | None = None
    if before_effective != after_effective and after_effective in ("manual", "android_manual"):
        # 生效来源确实切回人工时，服务端兜底停掉真实采集（即使暂停中或客户端未连上）。
        generation_fn = getattr(engine, "collector_generation", None)
        stopped_generation = generation_fn(t.id) if callable(generation_fn) else 0
        await engine.stop_collector(t.id)
    # 显式回执：客户端只能凭这里确认服务端停了哪一代，不能拿“保存成功”推断都停了。
    return _task_out(t).model_copy(update={
        "effective_danmaku_source": after_effective,
        "collector_stopped_generation": stopped_generation,
    })


@router.delete("/live/tasks/{tid}")
async def delete_task(tid: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    t = _own_task(tid, user, session)
    await get_engine().stop_collector(t.id)
    await get_engine().stop(t.id)
    # 删除后这些记录已没有任务入口；只删主行会留下永久孤儿。手机端确认框
    # 明确提示关联记录一并删除，全部在同一事务里，任一失败则整体回滚。
    for model in (UnansweredQuestion, DanmakuEvent, BroadcastLog, ClientError, LiveSession):
        session.exec(delete(model).where(model.task_id == tid))
    session.delete(t)
    session.commit()
    return {"ok": True}


@router.post("/live/tasks/{tid}/start-with-library", response_model=LiveTaskOut)
async def start_with_library(tid: int, body: PlaybackLibrary, user: User = Depends(get_current_user),
                             session: Session = Depends(get_session)):
    # 旧服务不识别此路径，避免回退后忽略选库参数而误播。
    return await _start_task(tid, user, session, False, body)


@router.post("/live/tasks/{tid}/start", response_model=LiveTaskOut)
async def start_task(tid: int, user: User = Depends(get_current_user), session: Session = Depends(get_session),
                     wait_for_live: bool = False):
    return await _start_task(tid, user, session, wait_for_live, None)


async def _start_task(tid: int, user: User, session: Session, wait_for_live: bool,
                      playback_library: PlaybackLibrary | None):
    t = _own_task(tid, user, session)
    engine = get_engine()
    from ..services.live_start_gate import WAIT_FOR_LIVE_INTENT, effective_danmaku_source

    effective_source = effective_danmaku_source(t.schedule_config, get_settings().danmaku_source)
    if playback_library is None and t.status == TaskStatus.RUNNING.value and engine.is_running(tid):
        return _task_out(t).model_copy(update={"effective_danmaku_source": effective_source})
    arm = wait_for_live and effective_source == "authorized_push"
    if arm:
        room = session.get(LiveRoom, t.room_id) if t.room_id is not None else None
        if room is None or room.user_id != user.id or not (room.room_id or "").strip():
            raise HTTPException(409, "请先选择要等待开播的直播间")
    # 房间级串行边界：开播 / 提交 / 取消共用同一把不可重入 ``room_serial``（进程内
    # 线程锁）。临界区只做同步的「占用检查 → 写 RUNNING + started_at → commit」，
    # **不跨 await 持锁**（阻塞式线程锁跨 await 会冻住事件循环）；锁释放后再
    # ``await engine.start(t)``。DB 占用判定（running/paused）是跨协程族 / 跨进程
    # 的第二道边界：挂起调度期间提交在 ``assert_room_free`` 看到 running → 409。
    claimed = False
    try:
        with spoken.account_serial(user.id), room_serial(t.room_id):
            begin_room_write(session)
            session.refresh(t)
            original_status = t.status
            original_started_at = t.started_at
            original_schedule = dict(t.schedule_config or {})
            selection = original_schedule.get("_playback_library")
            main = select(Script.id).where(
                Script.user_id == user.id, Script.enabled == True,  # noqa: E712
                Script.trigger == TriggerType.ALWAYS.value,
                Script.role.in_([Role.ANCHOR.value, Role.ASSISTANT.value]),
            ).limit(1)
            if playback_library is not None:
                selection = playback_library.model_dump()
            elif selection is None and t.status not in ACTIVE_TASK_STATUSES:
                # 旧页面/手机未传选库时，有本房主稿也不能再混入通用稿。
                if session.exec(main.where(Script.room_id == t.room_id)).first() is not None:
                    selection = PlaybackLibrary(room_id=t.room_id).model_dump()
            if selection is not None:
                if t.status in ACTIVE_TASK_STATUSES:
                    raise HTTPException(409, "本场已开始，请结束播报后再选择话术库")
                rid = selection["room_id"]
                _check_script_room(session, user.id, rid)
                if rid != t.room_id:
                    from ..services.grounded_rollout import room_access
                    if room_access(get_settings(), user.id, t.room_id).active:
                        raise HTTPException(409, "本房已启用专属资料问答，请使用本房话术库")
                if session.exec(main.where(Script.room_id == rid)).first() is None:
                    raise HTTPException(409, "所选话术库没有已启用的主循环话术，请先添加或换库")
            assert_room_free(session, user.id, t.room_id, exclude_task_id=t.id)
            # 原子占用：检查通过后立即落 running 并提交，释放锁后再启动调度；
            # 不再「先起调度、后补占用判定」。
            t.status = TaskStatus.RUNNING.value
            t.started_at = _utcnow()
            # 持久化这次显式选择，服务重启仍要求当前房间的新凭证；旧客户端默认不改变。
            schedule = dict(t.schedule_config or {})
            if selection is not None:
                schedule["_playback_library"] = selection
            if arm:
                schedule[WAIT_FOR_LIVE_INTENT] = True
            else:
                schedule.pop(WAIT_FOR_LIVE_INTENT, None)
            t.schedule_config = schedule
            session.add(t)
            session.commit()
            claimed = True
            session.refresh(t)
        # 锁外启动调度；启动只拉起播报调度，不自动连直播间：真实弹幕采集由用户
        # 显式点「开播」触发。
        if arm:
            await engine.start(t, wait_for_live=True)
        else:
            await engine.start(t)
    except RoomOccupied as exc:
        raise HTTPException(409, exc.detail) from None
    except Exception:
        if not claimed:
            session.rollback()
            raise
        # 启动失败：在同一把锁内回滚已写入的占用状态，房间不被残留占用，
        # 之后可正常再提交 / 再开播。
        with room_serial(t.room_id):
            session.refresh(t)
            t.status = original_status
            t.started_at = original_started_at
            t.schedule_config = original_schedule
            session.add(t)
            session.commit()
            session.refresh(t)
        raise
    return _task_out(t).model_copy(update={"effective_danmaku_source": effective_source})


@router.post("/live/tasks/{tid}/collector/start")
async def start_collector(
    tid: int,
    client_token: str | None = Query(default=None, max_length=128),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """接收已授权的入站直播事件；不会登录或打开直播平台。

    与「启动」分开是用户要求的：任务可以在播话术但不去采集，只有点了开播才连
    直播间。采集失败不影响已在跑的播报调度，所以这里返回 ok=False + 说明。
    `client_token` 绑定本次启动，供迟到的补偿停止精确识别，不误停后来重开的采集。
    """
    t = _own_task(tid, user, session)
    engine = get_engine()
    generation_fn = getattr(engine, "collector_generation", None)
    before_generation = generation_fn(tid) if callable(generation_fn) else None
    ok, message = await engine.start_collector(t, client_token=client_token)
    after_generation = generation_fn(tid) if callable(generation_fn) else None
    # created 表示本次请求真正创建了新采集（从而获得该令牌的定向取消权）；重复启动返回 already collecting 时为 false。
    created = (after_generation != before_generation) if before_generation is not None and after_generation is not None else None
    return {
        "ok": ok,
        "message": message,
        "collecting": engine.is_collecting(tid),
        "session_id": engine.current_session(tid),
        "generation": after_generation,
        "created": created,
    }


@router.post("/live/tasks/{tid}/collector/stop")
async def stop_collector(
    tid: int,
    expected_token: str | None = Query(default=None, max_length=128),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """下播：断开事件接收、撤销临时凭据；播报调度继续。

    兼容 e2d6508 及更早客户端：它们会把旧启动补偿的 `expected_token` 仍发到本路由，
    此时必须按令牌定向取消/停止，不能退化成本任务的普通停止去误关另一端新开的采集。
    新客户端的普通停止不带 `expected_token`，补偿改走独立 `cancel-start` 路由。
    """
    _own_task(tid, user, session)
    stopped = await get_engine().stop_collector(tid, expected_token=expected_token or None)
    if expected_token:
        message = "已取消对应启动" if stopped else "没有匹配的启动，未影响当前采集"
    else:
        message = "已停止采集" if stopped else "当前没有在采集"
    return {"ok": True, "message": message, "collecting": get_engine().is_collecting(tid)}


@router.post("/live/tasks/{tid}/collector/cancel-start")
async def cancel_collector_start(
    tid: int,
    client_token: str = Query(..., min_length=1, max_length=128),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """定向取消某次启动（旧启动回包/异常补偿专用独立路由；旧服务端返回 404，不会退化成普通停止误停新采集）。"""
    _own_task(tid, user, session)
    stopped = await get_engine().stop_collector(tid, expected_token=client_token)
    return {
        "ok": True,
        "message": "已取消对应启动" if stopped else "没有匹配的启动，未影响当前采集",
        "collecting": get_engine().is_collecting(tid),
    }


@router.post("/live/tasks/{tid}/stop", response_model=LiveTaskOut)
async def stop_task(tid: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    t = _own_task(tid, user, session)
    await get_engine().stop(t.id)
    t.status = TaskStatus.STOPPED.value
    t.stopped_at = _utcnow()
    session.add(t)
    session.commit()
    session.refresh(t)
    return _task_out(t)


@router.post("/live/tasks/{tid}/pause", response_model=LiveTaskOut)
async def pause_task(tid: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    t = _own_task(tid, user, session)
    get_engine().pause(t.id)
    await hub.emit(t.id, "REPORT", {"event": "paused", "paused": True})
    t.status = TaskStatus.PAUSED.value
    session.add(t)
    session.commit()
    session.refresh(t)
    return _task_out(t)


@router.post("/live/tasks/{tid}/resume", response_model=LiveTaskOut)
async def resume_task(tid: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    t = _own_task(tid, user, session)
    # 不在这里重建 runtime：暂停期间若改过配置，保存时已热重载；普通恢复必须保留当前段落剩余句子与已答/连跳统计。
    get_engine().resume(t.id)
    await hub.emit(t.id, "REPORT", {"event": "resumed", "paused": False})
    t.status = TaskStatus.RUNNING.value
    session.add(t)
    session.commit()
    session.refresh(t)
    return _task_out(t)


@router.get("/live/tasks/{tid}/stats")
def task_stats(tid: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    _own_task(tid, user, session)
    return get_engine().stats(tid)


# ================================================================ 弹幕

async def _broadcast_danmaku(task_id: int, items: list[dict]) -> None:
    """把已进缓冲的弹幕作为 DANMAKU 下发到控制台/监听页。

    真实采集在 `SchedulerEngine._ingest_collected` 里发同样的指令，这里补上
    HTTP 上报（手填 / 外部上报）这一路：否则「实时播报」区只显示 SPEAK，
    手填的弹幕只出现在「记录」页，界面上看不到观众刚说了什么。
    """
    for it in items:
        try:
            await hub.emit(task_id, "DANMAKU", {
                "msg_type": it.get("msg_type", "chat"),
                "nickname": it.get("nickname", ""),
                "content": it.get("content", ""),
                "source": (it.get("meta") or {}).get("source", "manual"),
            })
        except Exception:  # noqa: BLE001
            log.warning("弹幕展示下发失败 task=%s msg_id=%s", task_id, it.get("msg_id"), exc_info=True)


@router.post("/live/tasks/{tid}/messages", status_code=202)
async def upload_messages(tid: int, body: DanmakuBatch, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    t = _own_task(tid, user, session)
    accepted = 0
    pushed: list[dict] = []
    eng = get_engine()
    rt = eng.runtimes.get(t.id)
    for it in body.items:
        data = it.model_dump()
        data["meta"] = reported_meta(data.get("meta"))
        trace_id = eng.tracer.capture(
            t.id, it.msg_id,
            msg_type=it.msg_type,
            content_len=len(it.content or ""),
            captured_at=it.ts,
        )
        data["trace_id"] = trace_id
        if get_buffer().push(t.id, it.msg_id, eng.buffer_event(rt,data)):
            eng.tracer.enqueued(t.id, trace_id, "chat" if it.msg_type == "chat" else "noise")
            session.add(DanmakuEvent(
                user_id=user.id, room_id=t.room_id, task_id=t.id, msg_id=it.msg_id,
                msg_type=it.msg_type, nickname=it.nickname, content=it.content, meta=data["meta"],
            ))
            accepted += 1
            pushed.append(data)
        else:
            eng.tracer.filtered(t.id, trace_id, "duplicate_event_id")
    session.commit()
    if rt is not None and any(d.get("msg_type") == "chat" for d in pushed):
        eng._advance_cohost(rt)
        eng._schedule_background_prep(rt)
    await _broadcast_danmaku(t.id, pushed)
    return {"accepted": accepted, "duplicated": len(body.items) - accepted}


@router.get("/live/tasks/{tid}/danmaku", response_model=list[dict])
def list_danmaku(tid: int, limit: int = Query(50, ge=1, le=500), user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    t = _own_task(tid, user, session)
    rows = session.exec(
        select(DanmakuEvent).where(DanmakuEvent.task_id == t.id).order_by(DanmakuEvent.id.desc()).limit(limit)
    ).all()
    return [
        {"id": r.id, "msg_id": r.msg_id, "msg_type": r.msg_type, "nickname": r.nickname, "content": r.content,
         "source": stored_source(r.meta), "ts": r.ts.isoformat()}
        for r in reversed(rows)
    ]


# ================================================================ 播报控制

@router.post("/live/tasks/{tid}/speak", response_model=dict)
async def manual_speak(tid: int, body: ManualSpeakRequest, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """手动插播：不受暂停和频控限制，立即下发 SPEAK。"""
    t = _own_task(tid, user, session)
    try:
        result = await get_engine().manual_speak(t.id, body.text, body.role)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if result.get("reason") == "waiting_for_live":
        raise HTTPException(409, "正在等待直播间开播")
    return result


@router.post("/live/tasks/{tid}/skip", response_model=dict)
async def skip_speak(tid: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """跳过当前正在播放的一条。"""
    t = _own_task(tid, user, session)
    if not get_engine().is_running(t.id):
        raise HTTPException(409, "任务未启动")
    ok = await get_engine().skip_current(t.id)
    return {"delivered": ok}


@router.get("/live/tasks/{tid}/logs", response_model=list[dict])
def broadcast_logs(tid: int, limit: int = Query(50, ge=1, le=500), user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    t = _own_task(tid, user, session)
    rows = session.exec(
        select(BroadcastLog).where(BroadcastLog.task_id == t.id).order_by(BroadcastLog.id.desc()).limit(limit)
    ).all()
    return [
        {
            "id": r.id, "role": r.role, "trigger": r.trigger, "text": r.final_text, "cmd_id": r.audio_url,
            "latency_ms": r.latency_ms, "played": r.played, "played_at": r.played_at.isoformat() if r.played_at else None,
            "created_at": r.created_at.isoformat(),
        }
        for r in reversed(rows)
    ]


@router.post("/live/tasks/{tid}/first-frame")
async def mark_first_frame(
    tid: int,
    cmd_id: str = Query(...),
    latency_ms: int = 0,
    client_source: Literal["android", "web_console", "web_monitor"] = "android",
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """客户端本地首帧开始播放回报（与服务端已下发、本地播完严格区分，不代表观众已听到）。"""
    _own_task(tid, user, session)
    recorded = get_engine().notify_first_frame(tid, cmd_id, latency_ms=max(0, latency_ms), client_source=client_source)
    return {"ok": True, "recorded": recorded, "scope": "client_local_first_frame"}


@router.get("/live/tasks/{tid}/trace")
def task_trace(
    tid: int,
    limit: int = Query(50, ge=1, le=500),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """匿名弹幕全链路追踪摘要与最近事件（不含昵称与弹幕原文）。"""
    _own_task(tid, user, session)
    eng = get_engine()
    return {
        "summary": eng.tracer.summary(tid),
        "items": eng.tracer.recent(tid, limit=limit),
    }


@router.post("/live/tasks/{tid}/played")
async def mark_played(tid: int, cmd_id: str = Query(...), latency_ms: int = 0, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """客户端本地完成回报，不代表推流采集或观众收到。"""
    _own_task(tid, user, session)
    result = record_played(session, tid, cmd_id, latency_ms)
    if not result["ok"]:
        raise HTTPException(404 if result["reason"] == "not_found" else 422, result["reason"])
    if result["first_completion"]:
        eng = get_engine()
        eng.tracer.played(tid, cmd_id, latency_ms=max(0, latency_ms))
        eng.notify_played(tid, cmd_id)
    return result


@router.get("/live/tasks/{tid}/playback/summary")
def task_playback_summary(tid: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    _own_task(tid, user, session)
    scheduler = get_engine()
    return playback_summary(session, tid, scheduler.runtimes.get(tid), hub.subscriber_count(tid))


@router.get("/live/tasks/{tid}/playback/metrics")
def task_playback_metrics(
    tid: int,
    minutes: int = Query(60, ge=0, le=60 * 24 * 30),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """按时间窗聚合播报成功率与延迟分位；minutes=0 表示不限窗口。"""
    _own_task(tid, user, session)
    return broadcast_metrics(session, tid, minutes)


@router.get("/alerts", response_model=dict)
def alerts(
    task_id: int | None = None,
    minutes: int = Query(60, ge=1, le=60 * 24 * 30),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """当前该被注意的问题清单。只做判定，不发外部通知。"""
    if task_id:
        _own_task(task_id, user, session)
    engine_obj = get_engine()
    return evaluate_alerts(
        session,
        get_settings(),
        user.id,
        task_id,
        window_minutes=minutes,
        engine_obj=engine_obj,
    )


# ================================================================ 客户端异常

@router.post("/live/tasks/{tid}/client-error", response_model=dict)
def report_client_error(
    tid: int,
    body: ClientErrorIn,
    request: Request,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """前端异常上报，供排障与看板使用。

    刻意不返回 4xx 惩罚错误上报本身：上报失败不该让前端再崩一次。任务归属仍然校验，
    防止把错误记到别人的任务上。
    """
    _own_task(tid, user, session)
    if body.kind in {"playback", "synth"} and body.terminal_playback_failure and body.cmd_id:
        # 播放失败不消耗成功应答的去重冷却，并记录匿名追踪失败状态。
        get_engine().notify_playback_failed(tid, body.cmd_id, "synth_failed" if body.kind == "synth" else "playback_failed")
    return record_client_error(
        session,
        user.id,
        kind=body.kind,
        message=body.message,
        detail=body.detail,
        source=body.source,
        cmd_id=body.cmd_id,
        task_id=tid,
        ua=request.headers.get("user-agent", ""),
    )


@router.get("/client-errors", response_model=list[dict])
def client_error_list(
    task_id: int | None = Query(None),
    kind: str = Query("", max_length=32),
    limit: int = Query(50, ge=1, le=200),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    return list_client_errors(session, user.id, task_id=task_id, kind=kind, limit=limit)


@router.post("/client-errors", response_model=dict)
def report_client_error_global(
    body: ClientErrorIn,
    request: Request,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """没有具体任务时的上报入口（登录失败、任务列表加载失败之类）。

    有任务的错误走 `/live/tasks/{tid}/client-error`，那条路径会校验任务归属；
    这条不校验，因为还没选中任务。task_id 不采信请求体，统一记 None，
    避免用未经校验的 ID 把错误挂到别人的任务上。
    """
    return record_client_error(
        session,
        user.id,
        kind=body.kind,
        message=body.message,
        detail=body.detail,
        source=body.source,
        cmd_id=body.cmd_id,
        task_id=None,
        ua=request.headers.get("user-agent", ""),
    )


@router.get("/client-errors/summary", response_model=dict)
def client_error_summary(
    task_id: int | None = Query(None),
    hours: int = Query(24, ge=1, le=24 * 30),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    return error_summary(session, user.id, task_id=task_id, hours=hours)


# ================================================================ 场次与未答问题

@router.get("/live/tasks/{tid}/sessions", response_model=list[LiveSessionOut])
def list_live_sessions(
    tid: int,
    limit: int = Query(30, ge=1, le=200),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    _own_task(tid, user, session)
    return unanswered.list_sessions(tid, limit=limit)


@router.get("/live/sessions/{sid}/unanswered", response_model=UnansweredReportOut)
def session_unanswered(
    sid: int,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """一场直播的未答问题报告。

    口径与「宁可落空也不乱答」一致：凡是没命中话术库、最终只能回兜底话术的问题，
    都在这里。每条带出现次数、首次出现时间和原始问法，可直接照它补库。
    """
    row = session.get(LiveSession, sid)
    if not row or row.user_id != user.id:
        raise HTTPException(404, "场次不存在")
    report = unanswered.collect(sid)
    out = dict(report)
    out["markdown"] = unanswered.render_markdown(report)
    return UnansweredReportOut(**out)


@router.get("/live/sessions/{sid}/unanswered.md", include_in_schema=False)
def session_unanswered_markdown(
    sid: int,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """同一份报告的 Markdown 原文，控制台的「下载报告」直接拿它存成 .md。"""
    row = session.get(LiveSession, sid)
    if not row or row.user_id != user.id:
        raise HTTPException(404, "场次不存在")
    report = unanswered.collect(sid)
    return Response(
        content=unanswered.render_markdown(report),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="unanswered-s{sid}.md"'},
    )


@router.post("/live/sessions/{sid}/unanswered/rebuild", response_model=UnansweredReportOut)
def rebuild_unanswered_report(
    sid: int,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    """按库重算并重新落盘报告。服务重启或手工删过报告文件时用它补回来。"""
    row = session.get(LiveSession, sid)
    if not row or row.user_id != user.id:
        raise HTTPException(404, "场次不存在")
    report = unanswered.collect(sid)
    unanswered.save_report(report, sid)
    out = dict(report)
    out["markdown"] = unanswered.render_markdown(report)
    return UnansweredReportOut(**out)


# ================================================================ AI 话术 / TTS

@router.post("/ai/live-copy/generate", response_model=GenerateResponse)
async def generate(body: GenerateRequest, user: User = Depends(get_current_user)):
    r = await get_llm().generate_scripts(
        industry=body.industry, role=body.role, trigger=body.trigger,
        context=body.context, variables=body.variables, max_candidates=body.max_candidates,
    )
    return GenerateResponse(candidates=r.candidates, provider=r.provider, degraded=r.degraded)


@router.post("/ai/live-copy/rewrite-variables", response_model=RewriteResponse)
def rewrite(body: RewriteRequest, user: User = Depends(get_current_user)):
    text, missing = get_llm().rewrite_variables(body.template, body.variables)
    return RewriteResponse(text=text, missing=missing)


@router.get("/tts/revision")
def current_tts_revision(response: Response, user: User = Depends(get_current_user)):
    from ..services.tts import audio_revision
    response.headers["Cache-Control"] = "private, no-store"
    return {"tts_revision": audio_revision(get_tts())}


@router.post("/audio/synthesize")
async def synthesize(text: str = Query(..., min_length=1, max_length=300), voice_id: int | None = None, preview: bool = False, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    v = _usable_voice(session, voice_id, user.id)
    if preview and get_settings().tts_provider.lower() == "mock":
        raise HTTPException(409, "服务端为模拟模式，不能试听真实音色")
    if preview and v and not v.is_cloned and v.provider_voice_id not in {p.pid for p in voice_catalog.options(get_settings())}:
        raise HTTPException(409, "此音色不在当前服务端目录内，请刷新并重新选择")
    pid = v.provider_voice_id if v else voice_catalog.instance_default(get_settings())
    tts = get_tts()
    from ..services.tts import audio_stamp
    stamp = audio_stamp(tts)
    revision = stamp[0]
    key = tts.cache_key(text, pid)
    s = get_settings()
    # 缓存以 sha256 为键，扩展名随 provider 变化（wav / mp3），所以按 key.* 查找，
    # 且必须跳过 0 字节文件——早期 mock 实现曾产出空 WAV，会让接口一直返回空音频。
    cached_path = next((p for p in sorted(s.audio_dir.glob(f"{key}.*")) if p.is_file() and p.stat().st_size > 0), None)
    cached = cached_path is not None
    if cached:
        audio = cached_path.read_bytes()
        ext = cached_path.suffix.lstrip(".")
        dur = _estimate_duration_ms(audio, ext)
        target = cached_path
    else:
        try:
            # 走 single-flight：服务端预热与客户端请求同一句时只打一次上游
            audio, ext, dur = await tts.synthesize_cached(text, pid)
        except Exception as exc:  # noqa: BLE001
            # 合成失败不能把静音塞进缓存，否则这一句会永久哑掉；交给前端回退浏览器朗读
            log.warning("TTS 合成失败: %s", exc)
            raise HTTPException(status_code=503, detail="语音合成暂时不可用，请稍后重试") from exc
        if stamp != audio_stamp(tts):
            raise HTTPException(409, "合成参数已改变，请按新语速重试")
        if not audio:
            raise HTTPException(status_code=503, detail="语音合成返回空音频")
        actual = tts.actual_signature() if hasattr(tts, "actual_signature") else ""
        if actual.startswith("degraded:"):
            if preview:
                raise HTTPException(503, "未能合成所选音色，已停止试听；未播放备用音色")
            key = degraded_cache_key(key, actual)
        target = s.audio_dir / f"{key}.{ext}"
        write_cached_audio(target, audio)
    url = media_url(s.public_base_url, target.name)
    return {"url": url, "duration_ms": dur, "cached": cached, "sha256": key, "tts_revision": revision}


# ================================================================ WebSocket（播报指令下发）

def _user_from_token(token: str) -> User | None:
    s = get_settings()
    try:
        p = jwt.decode(token, jwt_signing_secret(), algorithms=[s.jwt_algorithm])
    except JWTError:
        return None
    with Session(engine) as session:
        try:
            user = session.get(User, int(p["sub"]))
        except (TypeError, ValueError, KeyError):
            return None
        return user if user and user.is_active else None


@router.websocket("/ws/live/{tid}")
async def ws_live(ws: WebSocket, tid: int, token: str = Query(...), role: str = Query("console")):
    user = _user_from_token(token)
    if not user:
        await ws.close(code=4401)
        return
    with Session(engine) as s:
        t = s.get(LiveTask, tid)
        if not t or t.user_id != user.id:
            await ws.close(code=4404)
            return
    # role 决定这一路是否承担出声：monitor = 手机伴听页，console = PC 控制台。
    # viewer 只收广播；未知角色仍按 console，保持旧客户端兼容。
    # SPEAK 只下发给其中一路，两路同时播会听成「左右声道不同步 + 回声」。
    await hub.subscribe(tid, ws, role=role)
    try:
        # 非暂停连接保留旧协议：首条仍可直接是 SPEAK。暂停重连必须同步状态。
        if hub.is_paused(tid):
            await ws.send_json({"cmd_id": uuid.uuid4().hex, "task_id": tid, "type": "REPORT",
                                "payload": {"event": "state", "paused": True}, "ts": _utcnow().timestamp()})
        while True:
            try:
                raw = await asyncio.wait_for(ws.receive_text(), timeout=WS_IDLE_TIMEOUT)
            except asyncio.TimeoutError:
                # 客户端 20s 一次心跳；浏览器后台标签会被节流到 1 分钟，留足余量
                log.info("ws idle timeout, closing task %s", tid)
                break
            try:
                m = json.loads(raw)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(m, dict):
                continue
            mtype = m.get("type")
            if mtype == "PING":
                await hub.emit(tid, "REPORT", {"event": "pong"})
            elif mtype == "PLAYED":
                if role == "viewer":
                    continue  # 监看端不能记录播放完成或释放出声端的占麦
                payload = m.get("payload") or {}
                if not isinstance(payload, dict):
                    continue
                cmd_id = payload.get("cmd_id")
                def _mark() -> dict:
                    with Session(engine) as s2:
                        return record_played(s2, tid, cmd_id, payload.get("latency_ms", 0))
                result = await asyncio.to_thread(_mark)
                if result["ok"] and result["first_completion"]:
                    eng = get_engine()
                    lat = payload.get("latency_ms", 0)
                    eng.tracer.played(tid, cmd_id, latency_ms=lat if isinstance(lat, int) else None)
                    eng.notify_played(tid, cmd_id)
            elif mtype == "MANUAL_TRIGGER" and role == "console":
                text = (m.get("payload") or {}).get("text", "")
                if text:
                    await get_engine().manual_speak(tid, text, Role.ANCHOR.value)
    except WebSocketDisconnect:
        pass
    finally:
        await hub.unsubscribe(tid, ws)


# ================================================================ Web 控制台

# ================================================================ TTS 音色与语音参数
#
# 为什么单独做这一组接口：.env 里的 TTS_VOICE 只能在启动时读，
# 换音色得改文件 + 重启，而音色是日常最常调的一项。
# 这里把覆盖值存进 app_settings，改完 3 秒内生效，不用重启。

@router.get("/tts/voices")
def tts_voices(user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    s = get_settings()
    items = [dict(id=p.pid, voice_id=v.id, name=p.label, group=p.group, model=p.model, note="")
             for p, v in _catalog_rows(session, s)]
    for v in session.exec(select(Voice).where(Voice.user_id == user.id, Voice.is_cloned.is_(True),
                                               Voice.status == "ready").order_by(Voice.id)).all():
        if not voice_catalog.compatible_clone(s, v.provider_voice_id):
            continue
        items.append(dict(id=v.provider_voice_id, voice_id=v.id, name=v.name, group="我的克隆",
                          model=s.tts_model, note="克隆"))
    current = voice_catalog.instance_default(s)
    if user.id != 1:
        return {"provider": s.tts_provider.lower(), "model": s.tts_model, "current": current, "voices": items}
    tts_keys = {k for k in settings_store.EDITABLE_KEYS if k.startswith("tts_")}
    overrides = {k: v for k, v in settings_store.get_overrides(session).items() if k in tts_keys}
    if voice_catalog.is_private_voice(overrides.get("tts_voice", "")):
        overrides.pop("tts_voice", None)
    return {"provider": s.tts_provider.lower(), "model": s.tts_model, "current": current,
            "env_default": s.tts_voice if not voice_catalog.is_private_voice(s.tts_voice) else "",
            "voices": items, "editable": sorted(tts_keys), "overrides": overrides}


@router.post("/tts/settings")
def tts_settings_update(
    body: dict,
    user: User = Depends(get_operator),
    session: Session = Depends(get_session),
):
    """改音色与语音参数。传空串表示清除覆盖、回到 .env 的值。

    改完调用 get_tts() 的缓存失效入口：合成结果按 cache_key(text, voice) 存盘，
    voice 变了自然会算新键，但合成参数指纹（synth_signature）也跟着变，
    预合成状态会显示为「待重合成」，不会拿旧音频冒充新音色。
    """
    if not isinstance(body, dict):
        raise HTTPException(422, "请求体必须是对象")
    allowed = {k for k in settings_store.EDITABLE_KEYS if k.startswith("tts_")}
    if set(body) - allowed:
        raise HTTPException(422, "不是可修改的语音设置")
    val = str(body.get("tts_voice") or "").strip()
    if val and val not in {v.pid for v in voice_catalog.options(get_settings())}:
        raise HTTPException(422, "请在任务中选用自己的克隆音色；服务端默认只接受当前目录的内置音色")
    changed: list[str] = []
    for key, raw in body.items():
        try:
            value = settings_store.validate(key, str(raw))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        settings_store.set_value(session, key, value)
        changed.append(key)
    settings_store.invalidate()
    s = get_settings()
    return {
        "ok": True,
        "changed": changed,
        "current_voice": voice_catalog.instance_default(s),
        "note": "已生效；正在播出的句子不打断，后续播报按新设置取音频。",
    }


@router.get("/llm/settings")
def llm_settings_get(
    user: User = Depends(get_operator),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    """读取大模型配置。key 只回「是否已设置」，绝不回传明文。"""
    return {
        "provider": settings_store.effective("llm_provider", settings.llm_provider),
        "base_url": settings_store.effective("llm_base_url", settings.llm_base_url),
        "model": settings_store.effective("llm_model", settings.llm_model),
        "timeout_seconds": settings_store.effective("llm_timeout_seconds", str(settings.llm_timeout_seconds)),
        "api_key_set": bool(settings.llm_api_key.strip()),

        "env_default": {
            "provider": settings.llm_provider,
            "base_url": settings.llm_base_url,
            "model": settings.llm_model,
            "timeout_seconds": settings.llm_timeout_seconds,
        },
        "editable": [k for k in settings_store.EDITABLE_KEYS if k.startswith("llm_")],
    }


@router.post("/llm/settings")
def llm_settings_update(
    body: dict,
    user: User = Depends(get_operator),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    """保存大模型配置。传空串表示清除覆盖、回到 .env 的值。"""
    if not isinstance(body, dict):
        raise HTTPException(422, "请求体必须是对象")
    allowed = {k for k in settings_store.EDITABLE_KEYS if k.startswith("llm_")}
    allowed.discard("llm_api_key")
    unknown = set(body) - allowed
    if unknown:
        raise HTTPException(422, f"不支持的设置项：{', '.join(sorted(unknown))}")
    changed: list[str] = []
    for key, raw in body.items():
        try:
            value = settings_store.validate(key, str(raw))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        settings_store.set_value(session, key, value)
        changed.append(key)
    settings_store.invalidate()
    get_llm().clear_cache()
    return {
        "ok": True,
        "changed": changed,
        "provider": settings_store.effective("llm_provider", settings.llm_provider),
        "model": settings_store.effective("llm_model", settings.llm_model),
        "note": "已生效；库外问答下一次即按新配置调用，无需重启。",
    }


@router.post("/llm/settings/test")
async def llm_settings_test(
    user: User = Depends(get_operator),
    settings: Settings = Depends(get_settings),
):
    """用一句极短的问题实测当前配置，返回是否真的连上了上游。"""
    active_provider = settings_store.effective("llm_provider", settings.llm_provider)
    if active_provider == "mock":
        return {"ok": False, "provider": "mock", "degraded": True, "sample": "", "note": "当前为离线模式，尚未验证外部模型"}
    r = await get_llm().generate_scripts(
        industry="通用", role="anchor", trigger="chat",
        context=["示例产品有什么特点"], variables={"nickname": "连通测试"}, max_candidates=1,
    )
    return {
        "ok": not r.degraded,
        "provider": r.provider,
        "degraded": r.degraded,
        "sample": (r.candidates[0] if r.candidates else ""),
        "note": "degraded=true 表示上游调用失败、已降级到模板句；请检查 key/地址/模型名。",
    }


@router.get("/web/config", response_model=dict)
def web_config(user: User = Depends(get_current_user), settings: Settings = Depends(get_settings)):
    return {
        "operator_config": user.id == 1,
        "version": settings.version,
        "risk_signature_channel_enabled": False,
        "llm_provider": settings.llm_provider,
        "tts_provider": settings.tts_provider,
        "danmaku_batch_window_ms": settings.default_danmaku_batch_window_ms,
        "industries": INDUSTRIES,
    }


INDUSTRIES = ["通用", "带货直播", "团购直播", "知识分享", "娱乐互动"]


@router.get("/", include_in_schema=False)
def index():
    return HTMLResponse(_INDEX_HTML)


@router.get("/console", include_in_schema=False)
def console():
    file = WEB_DIR / "index.html"
    if file.exists():
        return HTMLResponse(file.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>控制台未构建</h1><p>请确认 server/app/web/index.html 存在。</p>")


@router.get("/lan-info", include_in_schema=False)
def lan_info(request: Request, user: User = Depends(get_current_user)):
    base = get_settings().public_base_url.rstrip("/")
    return {"lan_ip": "", "lan_base": base, "port": get_settings().port, "public_base": base}


@router.get("/listen", include_in_schema=False)
def listen():
    """手机伴听页：手机浏览器打开后跟随 WebSocket 指令播放同一批 TTS 音频，外放被麦克风回采。"""
    file = WEB_DIR / "listen.html"
    if file.exists():
        return HTMLResponse(file.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>伴听页未构建</h1><p>请确认 server/app/web/listen.html 存在。</p>")


@router.get("/audio-probe", include_in_schema=False)
def audio_probe():
    """手机端声音诊断页：在手机上本地生成几段测试音，用来分清滋滋声来自音源还是播放链路。"""
    file = WEB_DIR / "audio-probe.html"
    if file.exists():
        return HTMLResponse(file.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>诊断页未构建</h1><p>请确认 server/app/web/audio-probe.html 存在。</p>")


_INDEX_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>Liora 服务端</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{font-family:system-ui,-apple-system,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;background:#0f1420;color:#e6ebf5;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}
.box{max-width:520px;padding:40px;text-align:center}h1{font-size:28px;margin:0 0 12px}p{color:#9aa6bb;line-height:1.7}
a{color:#5b9cff;text-decoration:none;font-weight:600}a:hover{text-decoration:underline}code{background:#1b2232;padding:2px 8px;border-radius:6px}</style></head>
<body><div class="box"><h1>Liora 服务端</h1><p>服务已启动。请打开 <a href="/api/v1/console">Web 控制台</a> 开始使用。<br>
在服务器上运行 <code>python manage.py init</code> 创建首个账号（或用 <code>BOOTSTRAP_ADMIN_PHONE</code> / <code>BOOTSTRAP_ADMIN_PASSWORD</code> 预设），登录后请立即改密。<br>接口文档 <a href="/docs">/docs</a></p></div></body></html>"""


# ================================================================ 一键初始化

@router.post("/seed/defaults", response_model=dict)
def seed_defaults(room_id: int | None = None, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """写入一批默认可播报话术（房间为空则作为全局话术）。"""
    from ..services.seeds import seed_default_scripts

    _check_script_room(session, user.id, room_id)
    n = seed_default_scripts(session, user.id, room_id)
    return {"created": n, "skipped": n == 0}


@router.post("/scripts/prefetch", response_model=dict)
async def scripts_prefetch(room_id: int | None = None, user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """批量预合成：把该房间（或全局）的话术一次性合成好，之后播报零延迟。"""
    q = select(Script).where(Script.user_id == user.id, Script.enabled == True)  # noqa: E712
    if room_id:
        q = q.where((Script.room_id == room_id) | (Script.room_id == None))  # noqa: E711
    rows = list(session.exec(q).all())
    anchor, assistant = _task_voices(session, user.id, room_id)
    stat = await prefetch_scripts(session, get_tts(), get_settings(), rows, anchor, assistant)
    await _reload_running_tasks(user.id, room_id)
    return {**stat, **_coverage(user.id, room_id)}


def _coverage(user_id: int, room_id: int | None) -> dict:
    """统计预合成覆盖率：多少条话术已经能零延迟播放。

    这里必须用 is_fresh 而不是 is_usable：改过文本、音频还是旧词的话术，
    文件齐全但播报时会落回实时合成，算进「已就绪」等于把覆盖率说高了。
    """
    from ..services.prefetch import is_fresh, is_prefetchable, is_usable, load_existing

    with Session(engine) as s:
        q = select(Script).where(Script.user_id == user_id, Script.enabled == True)  # noqa: E712
        if room_id:
            q = q.where((Script.room_id == room_id) | (Script.room_id == None))  # noqa: E711
        rows = list(s.exec(q).all())
        idx = load_existing(s, [x.id for x in rows if x.id])
    out_dir = get_settings().audio_dir
    # 覆盖率必须按「当前合成配置」算：换过 TTS 后旧厂商的音频虽然文件还在，
    # 但播出去是另一套音质，算进 ready 会让用户以为已经换好了。
    sig = get_tts().synth_signature()

    def items_of(script_id: int):
        return [v for (sid, _), v in idx.items() if sid == script_id]

    ready = sum(1 for x in rows if any(is_fresh(out_dir, v, x.text, sig) for v in items_of(x.id)))
    stale = sum(
        1
        for x in rows
        if any(is_usable(out_dir, v) for v in items_of(x.id))
        and not any(is_fresh(out_dir, v, x.text, sig) for v in items_of(x.id))
    )
    variable = sum(1 for x in rows if not is_prefetchable(x))
    return {
        "total": len(rows),
        "ready": ready,
        "stale": stale,
        "with_variables": variable,
        "coverage": round(ready / len(rows), 3) if rows else 0.0,
    }


@router.get("/scripts/prefetch/status", response_model=dict)
def scripts_prefetch_status(room_id: int | None = None, user: User = Depends(get_current_user)):
    """预合成覆盖率：多少条话术已经可以零延迟播放。"""
    return _coverage(user.id, room_id)


@router.get("/audio/orphans", response_model=dict)
def audio_orphans(keep_days: int = 7, user: User = Depends(get_operator)):
    """列出 audio/ 里没有任何 AudioItem 引用、且超过 keep_days 天的文件。只读。"""
    from ..services.prefetch import purge_orphans

    return purge_orphans(get_settings().audio_dir, keep_days=keep_days, dry_run=True)


@router.post("/audio/orphans/purge", response_model=dict)
def audio_orphans_purge(keep_days: int = 7, user: User = Depends(get_operator)):
    """真正删除孤儿音频。只删「无引用 + 够旧」的文件，实时合成的缓存删了也能重新合成。"""
    from ..services.prefetch import purge_orphans

    stat = purge_orphans(get_settings().audio_dir, keep_days=keep_days, dry_run=False)
    log.info("清理孤儿音频：扫描 %s 个，命中 %s 个，删除 %s 个", stat["scanned"], stat["orphans"], stat["removed"])
    return stat


# ================================================================ 控制台静态资源

def _web_file(name: str, media: str):
    file = WEB_DIR / name
    if not file.exists():
        raise HTTPException(status_code=404, detail=f"{name} 不存在")
    return Response(content=file.read_bytes(), media_type=media)


@router.get("/console/app.js", include_in_schema=False)
def console_js():
    return _web_file("app.js", "application/javascript; charset=utf-8")


@router.get("/console/audio-route.js", include_in_schema=False)
def console_audio_route_js():
    return _web_file("audio-route.js", "application/javascript; charset=utf-8")


@router.get("/console/style.css", include_in_schema=False)
def console_css():
    return _web_file("style.css", "text/css; charset=utf-8")


@router.get("/console/manifest.webmanifest", include_in_schema=False)
def console_manifest():
    return _web_file("manifest.webmanifest", "application/manifest+json")


@router.get("/console/icon.svg", include_in_schema=False)
def console_icon():
    return _web_file("icon.svg", "image/svg+xml")
