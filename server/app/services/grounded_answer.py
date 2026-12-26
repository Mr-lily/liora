"""Opt-in, bounded evidence route; the legacy library, model mocks and snippets
are not fallbacks for a failed verification. The default scheduler stays unchanged.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import grounded_claims as gc
from . import grounded_intent as intent
from . import grounded_public as public
from .grounded_rollout import room_access

POLICY_VERSION = "hotel-grounded-1"


@dataclass(frozen=True)
class Evidence:
    claim: gc.Claim
    excerpt: str
    source: str
    location: str
    revision: str
    valid_until: str

    def fingerprint(self):
        return hashlib.sha256(repr(self).encode()).hexdigest()


@dataclass(frozen=True)
class Result:
    text: str
    status: str
    evidence: tuple
    reasons: tuple
    cached: int = 0
    approval: tuple | None = None  # bound to the exact evidence read for this answer


def load_room(path: Path, user_id, room_id):
    if not room_id or not user_id:
        return {}
    # Operator-owned, atomically replaceable local export. Never scan unapproved
    # Word imports, synchronize documents, or trust the room title as company identity.
    try:
        with path.open("rb") as f:
            data = f.read(262145)
        if len(data) > 262144:
            return {}
        pack = json.loads(data)
        rooms = pack.get("rooms", [])
        if pack.get("schema") != 1 or not isinstance(rooms,list) or len(rooms) > 128:
            return {}
        selected = [r for r in rooms if isinstance(r,dict) and type(r.get("user_id")) is int and type(r.get("room_id")) is int
                    and r["user_id"] == user_id and r["room_id"] == room_id]
        return selected[0] if len(selected) == 1 else {}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _linked_ids(room):
    rows=room.get("facts",[])
    if not isinstance(rows,list) or len(rows)>240:
        return []
    return sorted({f["script_id"] for f in rows if isinstance(f,dict) and type(f.get("script_id")) is int and f["script_id"]>0})


def published_script_versions(user_id, room_id, ids):
    # Imported approvals stay subordinate to the actual room library. Never scan
    # all documents or use an unscoped/global Script as authority.
    try:
        from sqlmodel import Session,select
        from ..db.session import engine
        from ..models import Script
        with Session(engine) as db:
            rows=db.exec(select(Script.id,Script.text).where(Script.user_id==user_id,
                         Script.room_id==room_id,Script.enabled==True,Script.id.in_(ids),
                         Script.trigger.in_(["always","keyword"]))).all()
            return {i:hashlib.sha256(t.encode()).hexdigest() for i,t in rows}
    except Exception:
        return {}


def _local(room, ask, today, bindings=None):
    at = room.get("facts", [])
    if not isinstance(at,list) or len(at)>240:
        return [], "invalid_fact_pack"
    entity = room.get("entity","")
    chosen = []
    for fact in at:
        if (not isinstance(fact,dict) or fact.get("facet") != ask.facet
                or fact.get("entity") != entity or not public.current(fact, today)):
            continue
        if "script_id" in fact or "script_sha256" in fact:
            sid,ver=fact.get("script_id"),fact.get("script_sha256")
            if (fact.get("bound_user_id") != room.get("user_id") or fact.get("bound_room_id") != room.get("room_id")
                    or type(sid) is not int or not isinstance(ver,str) or len(ver)!=64
                    or (bindings or {}).get(sid) != ver):
                return [], "published_source_changed"
        raw, loc, rev = (fact.get(k,"") for k in ("excerpt","location","version"))
        if (not isinstance(raw,str) or not 1 <= len(raw) <= 140 or not isinstance(loc,str)
                or not 1 <= len(loc) <= 140 or not isinstance(rev,str) or not 1 <= len(rev) <= 96):
            return [], "invalid_local_evidence"
        claim = gc.parse_claim(ask.facet, raw, entity=entity)
        if claim is None or not gc.dated_claim_is_possible(claim,today):
            # An approved *related* claim that cannot be represented is not
            # permission to select a simpler one or replace it from the internet.
            return [], "ambiguous_local_evidence"
        chosen.append(Evidence(claim, raw, "local", loc, rev, fact["valid_until"]))
    exact_or_stricter = {ask.scope, {"guest":"only_guest","weekday":"weekday_only"}.get(ask.scope,"-")}
    applicable = [s for s in chosen if not ask.scope or s.claim.scope in exact_or_stricter]
    if chosen and not applicable:
        return [], "condition_unverified"
    return applicable, "local" if applicable else "missing"


def _result(asks, available, reasons, cached):
    spoken, used, missing = [], [], []
    for i, ask in enumerate(asks):
        if i in available:
            sentence, evs = available[i]
            spoken.append(sentence.rstrip("。.!！")+"。")
            used.extend(evs)
            # A conditional fact is useful, but not a full answer for all guests/dates.
            qualifier = {"guest":"非住客的", "weekday":"非工作日的", "weekend":"非周末的"}.get(evs[0].claim.scope)
            if qualifier and not ask.scope:
                missing.append(qualifier+gc.LABELS[ask.facet])
        else:
            label = gc.LABELS.get(ask.facet, "这个问题" if len(asks)==1 else "另一项")
            if label not in missing:
                missing.append(label)
    status = "unknown" if not spoken else "partial" if missing else "complete"
    if missing:
        spoken.append("、".join(missing)+"我还没核实，先不乱说。")
    if status == "partial" and any(not ask.scope and i in available and
                                   available[i][1][0].claim.scope in {"guest","weekday","weekend"}
                                   for i,ask in enumerate(asks)):
        reasons = [*reasons,"other_conditions_unverified"]
    return Result("".join(spoken),status,tuple(used),tuple(dict.fromkeys(reasons)),cached)


class GroundedAnswers:
    def __init__(self, settings, llm, search, fetch=public.fetch_original):
        self.settings, self.llm, self.search, self.fetch = settings, llm, search, fetch
        self.variants = OrderedDict()
        self._citations = OrderedDict()
        self.script_versions = published_script_versions

    def access(self, rt):
        return room_access(self.settings, rt.user_id, rt.room_id)

    def approval_stamp(self, rt):
        """Local, bounded send-time check. No model call, search or document traversal."""
        grant = self.access(rt)
        if not grant.active:
            return None
        room = load_room(self.settings.data_dir / "danmaku_approved.json", rt.user_id, rt.room_id)
        ids = _linked_ids(room)
        versions = self.script_versions(rt.user_id, rt.room_id, ids) if ids else {}
        return self._stamp(grant, room, versions, self.llm.grounded_identity(),
                           datetime.now(timezone(timedelta(hours=8))).date(), rt.cfg.danmaku_websearch)

    @staticmethod
    def _stamp(grant, room, versions, model, day, web):
        canonical = json.dumps([room, sorted(versions.items())], ensure_ascii=False, sort_keys=True)
        return (grant, hashlib.sha256(canonical.encode()).digest(), model, day, bool(web))

    def citation(self, user_id, room_id, fingerprint):
        """Local operator evidence lookup. Do not expose private coordinates anonymously."""
        return self._citations.get((user_id,room_id,fingerprint))

    @staticmethod
    def variant_binding(user_id,room_id,role,entity,model,es):
        """Stable binding for offline, human-reviewed model-written variants."""
        value = [POLICY_VERSION,user_id,room_id,role,entity,model,sorted(e.fingerprint() for e in es)]
        return hashlib.sha256(json.dumps(value,ensure_ascii=False).encode()).hexdigest()


    def _may_classify(self, ask, room, today, bindings, rt, public_ok):
        """Do not request a model vote for facts this room could never supply."""
        es, why = _local(room, ask, today, bindings)
        if es:
            return len({e.claim for e in es}) == 1
        if (why != "missing" or ask.facet not in gc.PUBLIC or ask.scope or not public_ok
                or not rt.cfg.danmaku_websearch or not self.access(rt).public
                or not self.search.enabled() or room.get("public_name_confirmed") is not True
                or room.get("public_name") != room["entity"]):
            return False
        pages = room.get("official_pages")
        return (isinstance(pages, list) and len(pages) <= 128 and any(
            isinstance(row, dict) and row.get("entity") == room["entity"] and
            row.get("kind") in ("operator", "authority") and isinstance(row.get("facets"), list)
            and ask.facet in row["facets"] and public.current(row, today)
            and public.canonical(row.get("url")) for row in pages
        ))

    async def answer(self, rt, question, deadline=None):
        grant = self.access(rt)
        if not grant.active:
            return _result([gc.Ask("")], {}, ["rollout_not_selected"], 0)
        path = self.settings.data_dir/"danmaku_approved.json"
        room = load_room(path, rt.user_id, rt.room_id)
        if not room or not isinstance(room.get("entity"), str) or not 1 <= len(room["entity"]) <= 40:
            return _result([gc.Ask("")], {}, ["no_approved_room"], 0)
        asks, public_ok = gc.understand(question, room["entity"])
        loop = asyncio.get_running_loop()
        end = min(deadline if deadline is not None else float("inf"), loop.time() + max(0.1,min(
            float(self.settings.danmaku_prepare_timeout_seconds), 6.0)))
        today = datetime.now(timezone(timedelta(hours=8))).date()
        ids = _linked_ids(room)
        async def versions():
            if not ids:
                return {}
            try:
                async with asyncio.timeout_at(end):
                    return await asyncio.to_thread(self.script_versions,rt.user_id,rt.room_id,ids)
            except (TimeoutError,OSError):
                return {}
        initial_versions = await versions()
        if grant != self.access(rt):
            return _result(asks, {}, ["rollout_changed"], 0)
        rows, pending, reasons = {}, {}, []
        # Literal known slots remain local and incur zero new model calls. Never
        # strip an unknown part of a compound question to manufacture a match.
        if grant.intent and len(asks) == 1 and not asks[0].facet:
            frame = intent.frame_for(question, room["entity"])
            # Offer only room-eligible sibling topics (e.g. opening vs refit);
            # no amounts, dates, document details or room identifiers leave here.
            eligible = tuple(f for f in intent.peers(frame) if self._may_classify(
                gc.Ask(f, frame.scope), room, today, initial_versions, rt, public_ok)) if frame else ()
            if frame and frame.witnessed_facet in eligible:
                sent = intent.packet(frame, eligible)
                # One bounded vote; always reserve time for factual retrieval/rewrite.
                cut = min(end - 0.20, loop.time() + 0.80)
                if cut <= loop.time():
                    reasons.append("intent_timeout")
                else:
                    model_before = self.llm.grounded_identity()
                    try:
                        async with asyncio.timeout_at(cut):
                            vote = await self.llm.classify_grounded_intent(sent)
                        if loop.time() >= cut:
                            raise TimeoutError
                    except TimeoutError:
                        reasons.append("intent_timeout")
                    except Exception:
                        reasons.append("intent_unavailable")
                    else:
                        if (grant != self.access(rt) or model_before != self.llm.grounded_identity()
                                or room != load_room(path, rt.user_id, rt.room_id)
                                or initial_versions != await versions()):
                            return _result(asks, {}, ["evidence_updated_retry"], 0)
                        voted = intent.accept(vote, sent, frame)
                        if voted is None:
                            reasons.append("intent_unverified")
                        else:
                            asks = [voted]
                            reasons.append("intent_confirmed")

        for i, ask in enumerate(asks):
            if not ask.facet:
                reasons.append("unresolved_intent")
                continue
            es, why = _local(room,ask,today,initial_versions)
            if es:
                rows[i] = es
            elif (why == "missing" and ask.facet in gc.PUBLIC and not ask.scope and public_ok
                  and rt.cfg.danmaku_websearch and grant.public):
                pending[i] = ask.facet
            else:
                reasons.append(why)
        async def find(facet):
            if grant != self.access(rt):
                return [], "rollout_changed"
            try:
                async with asyncio.timeout_at(min(end-0.12, loop.time()+2.1)):
                    return await public.resolve_public(room,facet,today,self.search,self.fetch)
            except TimeoutError:
                return [], "public_timeout"
            except Exception:
                return [], "public_unavailable"
        if pending:
            # Parallelize independent public slots, reserving time for grounded rewrite.
            publics = await asyncio.gather(*(find(f) for f in pending.values()))
            for i,(es, why) in zip(pending,publics):
                if es:
                    rows[i] = es
                else:
                    reasons.append(why)

        ready, work, cache_keys, packets = {}, {}, {}, []
        # The cache stores only text that crossed the fact check using this model,
        # style version and this exact set of still-current source atoms.
        model = self.llm.grounded_identity() if rows else ""
        for i, es in rows.items():
            claims = {e.claim for e in es}
            if len(claims) != 1:
                reasons.append("conflicting_sources")
                continue
            c = es[0].claim
            if c.facet in gc.PUBLIC and c.scope:
                reasons.append("ambiguous_date")
                continue
            key = (rt.user_id,rt.room_id,room["entity"],"assistant",POLICY_VERSION,model,asks[i],
                   tuple(sorted(e.fingerprint() for e in es)))
            cache_keys[i] = key
            if grant.model and key in self.variants:
                ready[i] = (self.variants[key],es)
                self.variants.move_to_end(key)
                continue
            binding = self.variant_binding(rt.user_id,rt.room_id,"assistant",room["entity"],model,es)
            preapproved = room.get("spoken_variants", [])
            if isinstance(preapproved,list):
                variants = [v.get("text") for v in preapproved[:128] if isinstance(v, dict)
                            and v.get("approved") is True and v.get("author") == "semantic_model"
                            and v.get("binding") == binding
                            and all(gc.equivalent_rewrite(v.get("text"),e.excerpt,e.claim) for e in es)]
                if variants:
                    ready[i] = (variants[0],es)
                    continue
            if not grant.model:
                reasons.append("no_approved_variant")
                continue
            work[i] = es
            # Opaque citation aliases are local to this call. Neither viewer/source
            # text, identifier, document locator, URL nor private nicknames are sent.
            packets.append({"id":f"f{i}", "facet":c.facet, "value":c.value,
                            "unit":c.unit,"scope":c.scope, "negative_question":asks[i].negative,
                            "role":"assistant"})
        cached = len(ready)
        fresh = {}
        if work:
            if grant != self.access(rt):
                return _result(asks, {}, ["rollout_changed"], 0)
            try:
                if end <= loop.time():
                    raise TimeoutError
                async with asyncio.timeout_at(end):
                    proposal = await self.llm.rewrite_grounded(packets)
                if loop.time() >= end:
                    raise TimeoutError
                if not isinstance(proposal,list) or len(proposal)>len(work):
                    proposal = []
            except TimeoutError:
                reasons.append("rewrite_timeout")
                proposal = []
            except Exception:
                reasons.append("rewrite_unavailable")
                proposal = []
            for i, es in work.items():
                texts = [p.get("text") for p in proposal if isinstance(p,dict) and p.get("id") == f"f{i}"]
                if (len(texts) != 1 or not all(gc.equivalent_rewrite(texts[0],e.excerpt,e.claim) for e in es)):
                    reasons.append("rewrite_unverified")
                    continue
                ready[i] = (texts[0].strip(),es)
                fresh[cache_keys[i]] = texts[0].strip()
        if (initial_versions != await versions() or room != load_room(path,rt.user_id,rt.room_id)
                or (rows and self.llm.grounded_identity() != model)
                or grant != self.access(rt) or today != datetime.now(timezone(timedelta(hours=8))).date()):
            return _result(asks, {}, ["evidence_updated_retry"], 0)
        self.variants.update(fresh)
        while len(self.variants)>256:
            self.variants.popitem(last=False)
        for _, es in ready.values():
            for ev in es:
                key = (rt.user_id,rt.room_id,ev.fingerprint())
                self._citations[key] = {"source":ev.source,"location":ev.location,"version":ev.revision,
                                        "valid_until":ev.valid_until}
                self._citations.move_to_end(key)
        while len(self._citations) > 512:
            self._citations.popitem(last=False)
        proof = self._stamp(grant, room, initial_versions, model if rows else self.llm.grounded_identity(),
                            today, rt.cfg.danmaku_websearch)
        return replace(_result(asks, ready, reasons, cached), approval=proof)
