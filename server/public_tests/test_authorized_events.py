"""Offline provider contract: HTTP, actual JWT authorization, SQLite and receipts; no platform calls."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.api.authorized_events import router
from app.core.config import get_settings
from app.core.security import create_access_token
from app.db.session import get_session
from app.models import DanmakuEvent, LiveRoom, LiveTask, User
from app.services import room_preview
from app.services.capture_evidence import reported_meta, stored_source
from app.services.deps import get_engine
from app.services.douyin_collector import AuthorizedEventReceiver

PATH="/api/v1/live/tasks/31/events"

class Hub:
    def __init__(self): self.seen=[]
    async def emit(self, *args): self.seen.append(args)

@pytest.fixture
def env(monkeypatch):
    import secrets
    import app.core.security as security
    test_secret=secrets.token_urlsafe(48)
    monkeypatch.setattr(security,"jwt_signing_secret",lambda:test_secret)
    db=create_engine("sqlite://",connect_args={"check_same_thread":False},poolclass=StaticPool)
    SQLModel.metadata.create_all(db)
    with Session(db) as ses:
        for owner in (1,2):
            ses.add(User(id=owner,phone=f"fixture-owner-{owner}",password_salt="unused",password_hash="unused"))
        ses.add(LiveRoom(id=11,user_id=1,room_id="demo-room"))
        ses.add(LiveRoom(id=12,user_id=2,room_id="other-room"))
        ses.add(LiveTask(id=31,user_id=1,room_id=11))
        ses.add(LiveTask(id=32,user_id=2,room_id=12))
        ses.commit()
    x=AuthorizedEventReceiver(user_id=1,room_pk=11,room_id="demo-room",task_id=31)
    other=AuthorizedEventReceiver(user_id=2,room_pk=12,room_id="other-room",task_id=32)
    eng=SimpleNamespace(event_receiver=lambda tid:{31:x,32:other}.get(tid),hub=Hub(),runtimes={})
    def session():
        with Session(db) as ses: yield ses
    app=FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session]=session
    app.dependency_overrides[get_engine]=lambda:eng
    def bearer(owner):return {"Authorization":"Bearer "+create_access_token(owner,get_settings()).access_token}
    with TestClient(app) as client:
        yield SimpleNamespace(client=client,x=x,eng=eng,db=db,bearer=bearer)
    db.dispose()

def key(env):
    obj=env.client.post(PATH+"/key",headers=env.bearer(1),json={"ttl_seconds":60})
    assert obj.status_code==200 and obj.headers["cache-control"]=="no-store"
    assert obj.json()["room_id"]=="demo-room"
    return {"X-Liora-Event-Token":obj.json()["token"]}

def batch(room="demo-room", event="fixture.a"):
    return {"room_id":room,"items":[{"event_id":event,"msg_type":"chat","content":"几点开始？"}]}

def test_persisted_once_and_source_visible_through_api(env):
    h=key(env);body=batch()
    for i in range(2):
        r=env.client.post(PATH,headers=h,json=body)
        assert r.status_code==202
        assert r.json()=={"accepted":1-i,"duplicated":i}
    assert env.x.snapshot()["accepted"]==1 and env.x.snapshot()["duplicates"]==1
    assert env.eng.hub.seen[0][2]["source"]=="authorized_push" and len(env.eng.hub.seen)==1
    with Session(env.db) as ses:
        [row]=ses.exec(select(DanmakuEvent)).all()
        assert (row.user_id,row.room_id,row.task_id)==(1,11,31)
        assert stored_source(row.meta)=="authorized_push"
    # Re-opening the receiver has an empty RAM counter; the database still
    # prevents a previously committed event from being delivered a second time.
    env.x.accepted=0
    assert env.client.post(PATH,headers=key(env),json=body).json()["accepted"]==0

def test_tokens_cannot_cross_account_task_or_room(env):
    assert env.client.post(PATH+"/key",json={}).status_code==401
    assert env.client.post(PATH+"/key",headers=env.bearer(2),json={}).status_code==404
    h=key(env)
    assert env.client.post(PATH.replace("31","32"),headers=h,json=batch("other-room")).status_code==401
    assert env.client.post(PATH,headers=h,json=batch("other-room")).status_code==403
    assert env.client.post(PATH,headers=env.bearer(1),json=batch()).status_code==401
    assert env.client.post(PATH+"/key",headers={"Authorization":"Bearer "+h["X-Liora-Event-Token"]},json={}).status_code==401
    with Session(env.db) as ses:
        t=ses.get(LiveTask,31);t.room_id=12;ses.add(t);ses.commit()
    assert env.client.post(PATH,headers=h,json=batch()).status_code==403
    assert env.eng.hub.seen==[]

def test_key_rotation_revoke_expiry_stop_and_inactive_owner(env):
    first=key(env);second=key(env)
    assert env.client.post(PATH,headers=first,json=batch()).status_code==401
    assert env.client.delete(PATH+"/key",headers=env.bearer(1)).status_code==204
    assert env.client.post(PATH,headers=second,json=batch()).status_code==401
    third=key(env);env.x._until=0
    assert env.client.post(PATH,headers=third,json=batch()).status_code==401
    fourth=key(env)
    with Session(env.db) as ses:
        u=ses.get(User,1);u.is_active=False;ses.add(u);ses.commit()
    assert env.client.post(PATH,headers=fourth,json=batch()).status_code==403
    asyncio.run(env.x.stop())
    assert not env.x.permits(fourth["X-Liora-Event-Token"])

def test_schema_limit_rate_and_no_forged_provenance(env):
    h=key(env)
    b=batch();b["items"][0]["source"]="platform"
    assert env.client.post(PATH,headers=h,json=b).status_code==422
    b=batch();b["items"]*=21
    assert env.client.post(PATH,headers=h,json=b).status_code==422
    assert env.client.post(PATH,headers=h,json={"room_id":"demo-room","items":["x"*34000]}).status_code==413
    assert env.client.post(PATH,headers=h,content="text").status_code==415
    env.x._budget=0;import time;env.x._refilled=time.monotonic()+2
    assert env.client.post(PATH,headers=h,json=batch()).status_code==429
    assert stored_source(reported_meta({"source":"authorized_push","liora_ingress_v1":"authorized"}))=="client_report"

def test_room_ids_keep_exact_case_and_leading_zeroes():
    for room in ["demo_Room-02","房间甲.7","00042","a:sub"]:
        assert room_preview.resolve(room)==room
    assert room_preview.resolve("https://live.douyin.com/00042")=="00042"
    assert room_preview.resolve("https://www.douyin.com/search/demo?live_web_rid=00042")=="00042"
    for link in ["https://example.invalid/secret","https://v.douyin.com/demo","../outside","https://u:p@live.douyin.com/00042"]:
        with pytest.raises(ValueError):room_preview.resolve(link)

def test_simultaneous_delivery_is_durable_and_idempotent(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from app.api.authorized_events import Event, _persist_once
    url="sqlite:///"+(tmp_path/"callback.sqlite").as_posix()
    db=create_engine(url,connect_args={"check_same_thread":False,"timeout":10})
    SQLModel.metadata.create_all(db)
    receiver=AuthorizedEventReceiver(user_id=1,room_pk=11,room_id="demo-room",task_id=31)
    event=Event(event_id="synthetic.same",content="重复回调测试")
    def write(_):
        with Session(db) as ses:
            accepted=_persist_once(ses,receiver,event) is not None
            ses.commit()
            return int(accepted)
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert sum(pool.map(write,range(12)))==1
    db.dispose()
    reopened=create_engine(url)
    with Session(reopened) as ses:
        assert _persist_once(ses,receiver,event) is None
        assert len(ses.exec(select(DanmakuEvent)).all())==1
    reopened.dispose()

def test_real_engine_collector_lifecycle_including_idle_stats(env, monkeypatch):
    from app.services import scheduler, unanswered
    from app.services.commands import CommandHub, DanmakuBuffer
    from app.services.llm import LLMGateway
    from app.services.scheduler import SchedulerEngine
    monkeypatch.setattr(scheduler,"engine",env.db)
    monkeypatch.setattr(unanswered,"engine",env.db)
    settings=get_settings()
    eng=SchedulerEngine(settings,LLMGateway(settings),CommandHub(),DanmakuBuffer())
    async def check():
        with Session(env.db) as ses:
            task=ses.get(LiveTask,31)
            ok,_=await eng.start_collector(task,client_token="local-start-a")
            assert ok
            before=eng.collector_generation(31)
            assert (await eng.start_collector(task,client_token="local-start-b"))[0]
        assert eng.collector_generation(31)==before
        status=eng.stats(31)
        assert not status["running"] and status["danmaku_source"]["kind"]=="authorized_push"
        assert status["danmaku_source"]["running"] and not status["danmaku_source"]["received_event"]
        receiver=eng.event_receiver(31)
        token,_=receiver.issue(60)
        assert not await eng.stop_collector(31,expected_token="local-start-b")
        assert receiver.permits(token)
        assert await eng.stop_collector(31,expected_token="local-start-a")
        assert not receiver.permits(token) and not eng.stats(31)["danmaku_source"]["running"]
    asyncio.run(check())
