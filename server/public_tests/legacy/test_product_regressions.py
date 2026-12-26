"""Public regressions. All documents, room IDs and scripts are generated in this file.

No real accounts or sample assets. The database is in-memory and scoped to each test.
These verify local product logic, not live provider/platform results.
"""
from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace

from docx import Document
import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.core.config import get_settings
from app.models import BroadcastLog, LiveRoom, LiveTask, Script
from app.models.word_import import WordImportItem, WordImportSource
from app.services import importer, room_boundary
from app.services.cohost_lane import CohostLane, Turn
from app.services.grounded_rollout import Access
from app.services.playback_receipts import playback_summary, record_played
from app.services.word_v2 import jobs

OWNER = 11
ROOM = 17
WELCOME = "欢迎来到我们的直播间，一起来看看演示内容吧。"
QUESTION = "样例入口在哪里？"
ANSWER = "入口在示例大厅。"

@pytest.fixture
def session(monkeypatch):
    # Never use the application's global engine or the operator's credentials.
    monkeypatch.setenv("WORD_IMPORT_V2_ENABLED", "true")
    monkeypatch.setenv("WORD_IMPORT_V2_ALLOWED_USER_IDS", str(OWNER))
    monkeypatch.setenv("WORD_IMPORT_V2_TEST_ROOM_IDS", str(ROOM))
    get_settings.cache_clear()
    db = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(db)
    try:
        with Session(db) as s:
            s.add(LiveRoom(id=ROOM, user_id=OWNER, room_id="70001", title="示例展厅"))
            s.commit()
            yield s
    finally:
        db.dispose()
        get_settings.cache_clear()

def sample(kind):
    d=Document()
    if kind=="internal":
        d.add_heading("拍摄注意事项", 1);d.add_heading("答疑", 2);d.add_heading("开场", 3)
        d.add_paragraph("欢迎各位光临示例展厅，拍摄结束请收起蓝色测试牌。")
    elif kind=="faq-table":
        d.add_heading("常见问答", 1)
        t=d.add_table(rows=2,cols=2)
        for i,text in enumerate(("问题","回答",QUESTION,ANSWER)):
            t.cell(i//2,i%2).text=text
    elif kind=="faq-dialogue":
        d.add_heading("常见问答", 1); d.add_paragraph("顾客："+QUESTION); d.add_paragraph("客服："+ANSWER)
    elif kind=="unverified-claims":
        d.add_heading("开场白", 1); d.add_paragraph("大床房到手二九九，购票后不退不换。")
    elif kind=="welcome":
        d.add_heading("开场白",1); d.add_paragraph(WELCOME)
    else:
        raise ValueError("unknown synthetic sample")
    buf=BytesIO(); d.save(buf); return buf.getvalue()

def process(s, kind):
    j, fresh = jobs.create_job(s, OWNER, ROOM, "hotel_v1", "synthetic-"+kind, sample(kind))
    assert fresh is True
    jobs.drain_pending(s); s.refresh(j)
    src=s.exec(select(WordImportSource).where(WordImportSource.job_id==j.id)).all()
    items=s.exec(select(WordImportItem).where(WordImportItem.job_id==j.id)).all()
    assert src, "the job must have parsed the generated Word file"
    return j,items

@pytest.mark.parametrize("kind", ["faq-table","faq-dialogue","unverified-claims"])
def test_protected_content_is_not_committed(session,kind):
    j,items=process(session,kind)
    assert items and not any(i.status=="committable" for i in items)
    if kind.startswith("faq"):
        assert all(i.usage=="faq" for i in items)
    if kind=="faq-table":
        # The answer cannot be dropped while the question slips into the spoken pool.
        assert len(items)==1 and len(items[0].source_ids)==2
    with pytest.raises(jobs.JobError):
        jobs.commit_job(session,j,OWNER,ROOM,[i.item_id for i in items],j.revision,"review-not-approved")
    session.rollback()
    assert session.exec(select(Script)).all()==[]

def test_internal_parent_is_not_overridden_by_speakable_child(session):
    j,items=process(session,"internal")
    assert not any(i.status=="committable" or i.usage=="script" for i in items)
    assert session.exec(select(Script)).all()==[]

def test_selected_spoken_script_enters_only_its_own_room_once(session):
    j,items=process(session,"welcome")
    assert len(items)==1 and items[0].status=="committable" and items[0].source_ids
    ids=[items[0].item_id]; rev=j.revision
    first=jobs.commit_job(session,j,OWNER,ROOM,ids,rev,"one-selected-item")
    again=jobs.commit_job(session,j,OWNER,ROOM,ids,rev,"one-selected-item")
    assert first==again
    rows=session.exec(select(Script)).all()
    assert [(x.user_id,x.room_id,x.text) for x in rows]==[(OWNER,ROOM,WELCOME)]

@pytest.mark.parametrize("state",["running","paused"])
def test_active_or_paused_room_protects_used_script_library(session,state):
    other_room=ROOM+1
    task=LiveTask(id=1,user_id=OWNER,room_id=other_room,name="演练任务",status=state,
                  schedule_config={"_playback_library":{"room_id":ROOM,"include_shared":False}})
    session.add(task);session.commit()
    assert room_boundary.script_rooms(task)=={ROOM}
    with pytest.raises(room_boundary.RoomOccupied):
        room_boundary.assert_room_free(session,OWNER,ROOM)
    room_boundary.assert_room_free(session,OWNER+1,ROOM)
    task.status="stopped";session.add(task);session.commit()
    room_boundary.assert_room_free(session,OWNER,ROOM)

def test_playback_receipt_is_scoped_idempotent_and_not_audience_proof(session):
    session.add(BroadcastLog(task_id=1,audio_url="synthetic-cmd",final_text="合成测试音句"));session.commit()
    assert not record_played(session,2,"synthetic-cmd",10)["ok"]
    assert record_played(session,1,"synthetic-cmd",42)=={"ok":True,"first_completion":True}
    assert record_played(session,1,"synthetic-cmd",99)=={"ok":True,"first_completion":False}
    row=session.exec(select(BroadcastLog)).one()
    assert row.latency_ms==42 and row.played
    result=playback_summary(session,1,None,1)
    assert result["scope"]=="local_playback_completion" and result["dispatched"]==result["local_completed"]==1

def test_cohost_ready_turn_does_not_wait_for_earlier_unready_and_yields_to_anchor():
    lane=CohostLane()
    slow=Turn("first","甲","第一个问题",9,1,Access(user_id=OWNER,room_id=ROOM,active=True))
    ready=Turn("second","乙","第二个问题",9,1,slow.grant)
    ready.result=SimpleNamespace(answer="演示回答")
    lane.turns.update({slow.trace:slow,ready.trace:ready})
    assert lane.ready() is ready and slow.result is None
    lane.reply_streak=2;lane.last_sales_at=10
    assert not lane.sales_due(15,10) and lane.sales_due(20,10)
    lane.invalidate_preparation()
    assert lane.ready() is None and set(lane.turns)=={"first","second"}

def test_old_csv_import_preserves_selected_roles_and_keywords():
    data=("text,role,trigger,keywords\n"
          "欢迎到演练直播间看看,anchor,always,\n"
          "入口在示例大厅,assistant,keyword,入口\n").encode()
    result=importer.parse_document("demo.csv", data)
    assert [(x.role,x.trigger,x.keywords,x.text) for x in result.items]==[
        ("anchor","always",[],"欢迎到演练直播间看看"),("assistant","keyword",["入口"],"入口在示例大厅")]

def test_seed_creates_no_inventory_or_policy_promises(session):
    from app.services.seeds import seed_default_scripts
    first=seed_default_scripts(session, OWNER, ROOM)
    assert first>0 and seed_default_scripts(session, OWNER, ROOM)==0
    rows=session.exec(select(Script).where(Script.user_id==OWNER,Script.room_id==ROOM)).all()
    assert len(rows)==first
    text=" ".join(r.text for r in rows)
    # A fresh deployment has no stock feed, price list, dispatch contract or refund policy.
    assert all(x not in text for x in ("库存不多","库存我这边","最后几件","48 小时内发货","七天无理由退换","粉丝专属价"))
    assert not any("库存" in (r.keywords or []) for r in rows)
