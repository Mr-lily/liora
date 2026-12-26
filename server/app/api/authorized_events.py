"""Receive events from an operator-authorized provider, without platform scraping."""
from __future__ import annotations
import logging
import math
import time
from typing import Literal
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import exists, insert, literal, select
from sqlmodel import Session
from ..core.security import get_current_user
from ..db.session import get_session
from ..models import DanmakuEvent, LiveRoom, LiveTask, User, utcnow
from ..services.deps import get_engine

router = APIRouter(prefix="/api/v1/live/tasks", tags=["Authorized event input"])
log = logging.getLogger("liora.authorized_events")
MAX_BYTES = 32 * 1024

class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

class Lifetime(Strict):
    ttl_seconds: int = Field(default=3600, ge=60, le=86400)

class Event(Strict):
    event_id: str = Field(min_length=1, max_length=96, pattern=r"^[A-Za-z0-9._:-]+$")
    msg_type: Literal["chat","member","like","gift","room_stats"] = "chat"
    content: str = Field(default="", max_length=1000)
    nickname: str = Field(default="", max_length=80)
    ts: float | None = None

class Batch(Strict):
    room_id: str = Field(min_length=1, max_length=64)
    items: list[Event] = Field(min_length=1, max_length=20)

def _owner(tid, user, session, engine):
    task = session.get(LiveTask, tid)
    room = session.get(LiveRoom, task.room_id) if task and task.user_id == user.id and task.room_id else None
    if room is None or room.user_id != user.id:
        raise HTTPException(404, "本账号没有这个任务或直播间")
    receiver = engine.event_receiver(tid)
    if not receiver or not receiver.active or receiver.identity != (user.id, room.id, tid) or receiver.room_id != room.room_id:
        raise HTTPException(409, "请先开启当前房间的弹幕接收")
    return receiver

@router.post("/{tid}/events/key")
async def issue(tid: int, body: Lifetime, response: Response, user: User = Depends(get_current_user),
                session: Session = Depends(get_session), engine=Depends(get_engine)):
    receiver = _owner(tid, user, session, engine)
    token, expires = receiver.issue(body.ttl_seconds)
    response.headers["Cache-Control"] = "no-store"
    return {"token":token,"room_id":receiver.room_id,"endpoint":f"/api/v1/live/tasks/{tid}/events","expires_at":expires}

@router.delete("/{tid}/events/key", status_code=204)
async def revoke(tid: int, user: User = Depends(get_current_user), session: Session = Depends(get_session),
                 engine=Depends(get_engine)):
    _owner(tid,user,session,engine).revoke()
    return Response(status_code=204)

def _authorized_receiver(tid, token, session, engine):
    receiver = engine.event_receiver(tid)
    if not receiver or not receiver.permits(token or ""):
        raise HTTPException(401, "接入密钥无效、过期或已撤销")
    owner, room_pk, task_id = receiver.identity
    task = session.get(LiveTask,tid)
    room = session.get(LiveRoom,room_pk)
    user = session.get(User,owner)
    if not (task and room and user and user.is_active and tid == task_id and task.user_id == owner
            and room.user_id == owner and task.room_id == room_pk and room.room_id == receiver.room_id):
        raise HTTPException(403, "任务或房间授权已失效")
    rt = engine.runtimes.get(tid)
    if rt and (rt.user_id != owner or rt.room_id != room_pk):
        raise HTTPException(409, "任务正在切换房间，请重新开启接收")
    return receiver

async def _read(request):
    content = request.headers.get("content-type","").split(";")[0].strip().lower()
    if content != "application/json":
        raise HTTPException(415,"需要 application/json")
    payload = bytearray()
    async for chunk in request.stream():
        if len(chunk)+len(payload) > MAX_BYTES: raise HTTPException(413,"单批请小于 32 KiB")
        payload.extend(chunk)
    try: parsed = Batch.model_validate_json(bytes(payload))
    except ValidationError as exc: raise HTTPException(422,"事件格式不符合约定") from exc
    now=time.time()
    if any((e.msg_type == "chat" and not e.content.strip()) or (
            e.ts is not None and (not math.isfinite(e.ts) or e.ts < now-900 or e.ts > now+30))
           for e in parsed.items):
        raise HTTPException(422,"评论不能为空；ts 须为近期 Unix 秒")
    return parsed

def _persist_once(session: Session, receiver, event: Event):
    owner, room_pk, tid=receiver.identity
    msg_id = "push:" + event.event_id
    table=DanmakuEvent.__table__
    meta={"source":"authorized_push","liora_ingress_v1":"authorized"}
    values=dict(user_id=owner,room_id=room_pk,task_id=tid,msg_id=msg_id,
                msg_type=event.msg_type,nickname=event.nickname,content=event.content,meta=meta,ts=utcnow())
    # A single SQLite write checks and appends. No pre-read/insert race, no second
    # permanent copy of viewer data. Retries remain idempotent while the row exists.
    missing=~exists().where(table.c.user_id==owner,table.c.room_id==room_pk,table.c.task_id==tid,table.c.msg_id==msg_id)
    stmt=insert(table).from_select(list(values),select(*[literal(v,type_=table.c[k].type)
                                   for k,v in values.items()]).where(missing)).returning(table.c.id)
    if session.execute(stmt).scalar_one_or_none() is None: return None
    return {"msg_id":msg_id,"msg_type":event.msg_type,"nickname":event.nickname,"content":event.content,
            "ts":event.ts or time.time(),"meta":meta}

@router.post("/{tid}/events",status_code=202)
async def ingest(tid: int, request: Request, x_liora_event_token: str | None = Header(default=None),
                 session: Session = Depends(get_session), engine=Depends(get_engine)):
    first=engine.event_receiver(tid)
    if not first or not first.permits(x_liora_event_token or ""):
        raise HTTPException(401,"接入密钥无效、过期或已撤销")
    body=await _read(request)
    receiver=_authorized_receiver(tid,x_liora_event_token,session,engine)
    if receiver is not first or body.room_id != receiver.room_id:
        raise HTTPException(403,"回调房间与密钥不一致")
    if not receiver.allow_batch(len(body.items)):
        raise HTTPException(429,"接收太快，请稍后重试",headers={"Retry-After":"1"})

    accepted=[v for item in body.items if (v:=_persist_once(session,receiver,item)) is not None]
    session.commit()
    duplicate=len(body.items)-len(accepted)
    receiver.accepted+=len(accepted)
    receiver.duplicates+=duplicate
    receiver.last_received_at=time.time()
    rt=engine.runtimes.get(tid)
    # An idle task still records and displays events; it does not replay old
    # questions into a newly started live session.
    if rt:
        for ev in accepted:
            trace=engine.tracer.capture(tid,ev["msg_id"],msg_type=ev["msg_type"],content_len=len(ev["content"]),captured_at=ev["ts"])
            ev["trace_id"]=trace
            if engine.buffer.push(tid,ev["msg_id"],engine.buffer_event(rt,ev)):
                engine.tracer.enqueued(tid,trace,"chat" if ev["msg_type"]=="chat" else "noise")
        if any(ev["msg_type"]=="chat" for ev in accepted):
            engine._advance_cohost(rt)
            engine._schedule_background_prep(rt)
    for ev in accepted:
        if engine.event_receiver(tid) is not receiver: break
        try:
            await engine.hub.emit(tid,"DANMAKU",{"msg_type":ev["msg_type"],"nickname":ev["nickname"],
                "content":ev["content"],"source":"authorized_push","trace_id":ev.get("trace_id","")})
        except Exception:  # durable receipt still succeeds when a viewer disconnects
            log.warning("Event recorded; live display unavailable for task %s",tid)
    return {"accepted":len(accepted),"duplicated":duplicate}
