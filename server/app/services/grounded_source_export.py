"""Local, two-step export of already published Word script facts. No live DB writes."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import grounded_claims as gc
from .word_v2.rules import judge_usage_with_context

_MAX_ROWS = 1000


class NotEligible(ValueError):
    pass


def _sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _json(value, default):
    try:
        data = json.loads(value)
        return data if type(data) is type(default) else default
    except (TypeError,ValueError):
        return default


def _utc(value):
    try:
        moment = datetime.fromisoformat(value)
        return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return datetime.min.replace(tzinfo=timezone.utc)


def inspect_sources(snapshot, account, room, job, entity, valid_from, valid_until, *, now=None):
    """Only eligible *published* text is returned; coordinates/revisions are bound at review time."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone(timedelta(hours=8))).date()
    try:
        start,end = date.fromisoformat(valid_from),date.fromisoformat(valid_until)
    except (TypeError,ValueError):
        raise NotEligible("有效期须为 YYYY-MM-DD") from None
    if not start <= today <= end or end > today+timedelta(days=90):
        raise NotEligible("须明确当前有效、至多 90 天的复核期限")
    if not all(type(x) is int and x>0 for x in (account,room,job)) or not re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9· -]{2,40}",entity):
        raise NotEligible("须指定内部账号、房间、任务和已核主体")
    path=Path(snapshot).resolve(strict=True)
    if not path.is_file() or (Path(str(path)+"-wal").exists() and Path(str(path)+"-wal").stat().st_size):
        raise NotEligible("只接受已经一致性备份的只读 SQLite 快照，不读含未合并 WAL 的原库")
    if path.stat().st_size == 0:
        raise NotEligible("没有可复核的快照")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        j=db.execute("""SELECT j.doc_sha256,j.receipt,j.revision,j.expires_at FROM word_import_jobs j
                  JOIN live_rooms r ON j.room_id=r.id AND j.user_id=r.user_id
                  WHERE j.id=? AND j.user_id=? AND j.room_id=? AND j.status='committed' AND j.scrubbed=0""",
                     (job,account,room)).fetchone()
        if not j or _utc(j["expires_at"])<=now or not re.fullmatch("[0-9a-f]{64}",j["doc_sha256"] or ""):
            raise NotEligible("没有当前账号房间下可使用的已提交、未过期且未擦除的任务")
        ids=_json(j["receipt"],{}).get("created_ids")
        if not isinstance(ids,list) or not 0<len(ids)<=240 or any(type(x) is not int or x<=0 for x in ids):
            raise NotEligible("没有可信的已写入脚本回执")
        q=",".join("?" for _ in ids)
        scripts=db.execute(f"""SELECT id,text,variables FROM scripts WHERE user_id=? AND room_id=?
                     AND enabled=1 AND trigger IN ('always','keyword') AND id IN ({q})""",(account,room,*ids))
        by_text={}
        for row in scripts:
            if _json(row["variables"],["?"])==[]:
                by_text.setdefault(row["text"],[]).append(row["id"])
        raw=db.execute("""SELECT source_id,section_path,kind,block_index,table_index,row,col,char_start,char_end,text,doc_sha256
                         FROM word_import_sources WHERE job_id=? LIMIT ?""",(job,_MAX_ROWS+1)).fetchall()
        if len(raw)>_MAX_ROWS or sum(len(s["text"] or "") for s in raw)>250000:
            raise NotEligible("单份超出候选审核范围；未导出")
        blocks=[]
        for row in raw:
            b=dict(row)
            try:
                section=json.loads(b["section_path"])
            except (ValueError,TypeError):
                raise NotEligible("无有效章节坐标；未导出") from None
            if (not isinstance(section,list) or any(not isinstance(label,str) or not label for label in section)
                    or not isinstance(b["text"],str) or not isinstance(b["source_id"],str)
                    or not b["source_id"] or type(b["block_index"]) is not int
                    or type(b["char_start"]) is not int or type(b["char_end"]) is not int
                    or b["doc_sha256"]!=j["doc_sha256"]):
                raise NotEligible("无有效出处坐标；未导出")
            b["section_path"]=section
            b["is_table_header"]=b["kind"]=="table_cell" and b["row"]==0
            blocks.append(b)
        block_by_id={b["source_id"]:b for b in blocks}
        if len(block_by_id)!=len(blocks):
            raise NotEligible("出处坐标重复；未导出")
        rows=db.execute("""SELECT item_id,draft_text,source_ids,fact_ids,blocking_reason
                     FROM word_import_items WHERE job_id=? AND usage='script' AND status='committed'
                     LIMIT 241""",(job,)).fetchall()
        if len(rows)>240:
            raise NotEligible("单份超过 240 条；未导出")
        proposals=[]
        for item in rows:
            text=item["draft_text"]
            matches=by_text.get(text,[])
            refs=_json(item["source_ids"],[])
            if len(matches)!=1 or len(refs)!=1 or _json(item["blocking_reason"],["?"])!=[]:
                continue
            src=block_by_id.get(refs[0])
            if (not src or src["doc_sha256"]!=j["doc_sha256"] or src["kind"]!="paragraph"
                    or src["text"].strip()!=text or src["char_start"]<0 or src["char_end"]-src["char_start"]!=len(text)):
                continue
            use=judge_usage_with_context([src],blocks)
            if use.usage!="script" or not use.clear or not all(type(x) is str for x in src["section_path"]):
                continue
            # A price/date whose original confirmed fact had another product,
            # condition/time slice or manual supplement cannot be simplified here.
            linked=_json(item["fact_ids"],["?"])
            if len(linked)>40 or any(not isinstance(fid,str) for fid in linked):
                continue
            if linked:
                fm=",".join("?" for _ in linked)
                verified=db.execute(f"""SELECT status,origin,product,time_cond,conditions,source_ids FROM word_import_facts
                                        WHERE job_id=? AND fact_id IN ({fm})""",(job,*linked)).fetchall()
                if len(verified)!=len(linked) or any(
                    f["status"]!="confirmed" or f["origin"]!="word" or f["product"] not in ("",entity)
                    or f["time_cond"] or _json(f["conditions"],["?"])!=[]
                    or _json(f["source_ids"],[])!=refs for f in verified):
                    continue
            typed=[(k,c) for k in gc.LABELS if (c:=gc.parse_claim(k,text,entity=entity))]
            if len(typed)!=1 or not gc.dated_claim_is_possible(typed[0][1],today):
                continue
            k,_=typed[0]
            data={"entity":entity,"facet":k,"excerpt":text,"version":j["doc_sha256"],
                  "location":f"job{job}:{src['source_id']}:p{src['block_index']}:{src['char_start']}-{src['char_end']}",
                  "approved":True,"valid_from":valid_from,"valid_until":valid_until,
                  "bound_user_id":account,"bound_room_id":room,"script_id":matches[0],"script_sha256":_sha(text)}
            binding=[account,room,job,j["revision"],item["item_id"],data]
            key=_sha(json.dumps(binding,ensure_ascii=False,sort_keys=True))[:24]
            proposals.append((key,data))
        return proposals


def approved_pack(proposals, selected, account, room, entity):
    mapped=dict(proposals)
    if not selected or len(set(selected))!=len(selected) or any(k not in mapped for k in selected):
        raise NotEligible("须逐条选择本次复核指纹；未选择、重复或已变更时整批不导出")
    if any((mapped[k].get("bound_user_id"),mapped[k].get("bound_room_id"),mapped[k].get("entity"))
           != (account,room,entity) for k in selected):
        raise NotEligible("复核归属已改变，禁止换账号、直播间或主体")
    return {"schema":1,"rooms":[{"user_id":account,"room_id":room,"entity":entity,
            "public_name_confirmed":False,"official_pages":[],"facts":[mapped[k] for k in selected]}]}


def main(argv=None):
    ap=argparse.ArgumentParser(description="审核已经进入指定房间话术库的可追溯 Word 事实；不改原库、不开新服务")
    ap.add_argument("action",choices=["review","export"])
    for option in ("snapshot","entity","valid-from","valid-until"):
        ap.add_argument("--"+option,required=True)
    for option in ("account","room","job"):
        ap.add_argument("--"+option,required=True,type=int)
    ap.add_argument("--approve",action="append",default=[],help="明确同意此条可用于弹幕应答；每条一个复核指纹")
    ap.add_argument("--out",help="新的待核 JSON 文件；不覆盖或激活运行中知识包")
    a=ap.parse_args(argv)
    try:
        choices=inspect_sources(a.snapshot,a.account,a.room,a.job,a.entity,a.valid_from,a.valid_until)
        if a.action=="review":
            if a.approve or a.out:
                raise NotEligible("review 不能批准或写文件")
            for k,f in choices:
                print(f"{k} | {f['location']} | {f['excerpt']}")
            print(f"{len(choices)} 条可复核；尚未导出。")
            return 0
        pack=approved_pack(choices,a.approve,a.account,a.room,a.entity)
        dest=Path(a.out or "")
        if dest.suffix.lower()!=".json" or dest.name.lower()=="danmaku_approved.json":
            raise NotEligible("只能导出成新的 .json 待核文件，不能直接激活或覆盖服务端知识包")
        content=json.dumps(pack,ensure_ascii=False,indent=2)
        with dest.open("x",encoding="utf-8") as out:
            out.write(content+"\n")
        print(f"已导出{len(a.approve)}条；未更改运行中服务或数据库。")
        return 0
    except (NotEligible,OSError,sqlite3.Error,TypeError,KeyError,ValueError) as exc:
        print(str(exc) if isinstance(exc,NotEligible) else "读取/写入失败或快照格式不符；未激活。")
        return 2


if __name__=="__main__":
    raise SystemExit(main())
