"""Run the deployed ASGI application against a fresh DB and deny external network I/O."""
from __future__ import annotations
import os
from pathlib import Path
import secrets
import subprocess
import sys

def test_real_app_with_private_database(tmp_path):
    env = {**os.environ,
        "DATA_ROOT": str(tmp_path), "DATABASE_URL": "sqlite:///" + (tmp_path/"test.sqlite").as_posix(),
        "BOOTSTRAP_ADMIN_PHONE": "10000000001", "BOOTSTRAP_ADMIN_PASSWORD": secrets.token_urlsafe(21),
        "JWT_SECRET": secrets.token_urlsafe(40), "PUBLIC_BASE_URL": "http://localhost:8000",
        "TTS_PROVIDER": "mock", "TTS_FALLBACK_PROVIDER": "none", "LLM_PROVIDER": "mock",
        "WEBSEARCH_PROVIDER": "none", "DANMAKU_WEBSEARCH": "false", "DANMAKU_SOURCE": "manual",
        "TTS_API_KEY": "", "LLM_API_KEY": "", "WEBSEARCH_API_KEY": "", "TRUSTED_PROXIES": "",
        "WORD_IMPORT_V2_ENABLED": "true", "WORD_IMPORT_V2_ALLOWED_USER_IDS": "1", "WORD_IMPORT_V2_TEST_ROOM_IDS": "1",
        "DANMAKU_GROUNDED_ANSWERS": "false", "PYTHONDONTWRITEBYTECODE":"1", "PYTHONIOENCODING":"utf-8",
    }
    root = Path(__file__).resolve().parents[1]
    # The child reads its own env before importing the server's cached Settings/SQL engine.
    p = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--exercise"], cwd=root,
                       env=env, capture_output=True, text=True, encoding="utf-8", timeout=45)
    assert p.returncode == 0, (p.stdout + p.stderr)[-2800:]

def _exercise():
    import io
    import socket
    import time
    from urllib.parse import urlsplit
    from ipaddress import ip_address
    def local(host):
        if isinstance(host, bytes): host = host.decode("ascii")
        if host in (None, "", "localhost"): return True
        try: return ip_address(host).is_loopback
        except ValueError: return False
    def guard_connect(fn):
        def go(sock, address, *args, **kwargs):
            if isinstance(address, tuple) and not local(address[0]):
                raise AssertionError("external network disabled during self-host test")
            return fn(sock, address, *args, **kwargs)
        return go
    lookup = socket.getaddrinfo
    def local_lookup(host, *args, **kwargs):
        if not local(host): raise AssertionError("external DNS disabled during self-host test")
        return lookup(host, *args, **kwargs)
    socket.socket.connect = guard_connect(socket.socket.connect)
    socket.socket.connect_ex = guard_connect(socket.socket.connect_ex)
    socket.getaddrinfo = local_lookup
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from fastapi.testclient import TestClient
    from docx import Document
    from sqlmodel import Session
    from app.core.config import get_settings
    from app.core.security import new_password_record
    from app.db.session import engine
    from app.models import User
    from app.main import app
    pre = "/api/v1"
    with TestClient(app) as c:
        info = c.get(pre + "/config").json()
        assert info["audio_mode"] == "mock" and info["version"] == "0.4.7"
        assert c.get(pre + "/client/latest").json()["available"] is False
        assert c.get(pre + "/live/rooms").status_code == 401
        owner = {"phone":os.environ["BOOTSTRAP_ADMIN_PHONE"], "password":os.environ["BOOTSTRAP_ADMIN_PASSWORD"]}
        token = c.post(pre+"/auth/login",json=owner).json()["access_token"]; hdr={"Authorization":f"Bearer {token}"}
        assert c.get(pre+"/auth/me", headers=hdr).json()["is_admin"]
        password = secrets.token_urlsafe(20)
        salt, digest = new_password_record(password)
        with Session(engine) as db:
            db.add(User(phone="10000000002",password_salt=salt,password_hash=digest)); db.commit()
        other = c.post(pre+"/auth/login",json={"phone":"10000000002","password":password}).json()["access_token"]
        user_hdr={"Authorization":f"Bearer {other}"}
        for method, route in (("get","/llm/settings"),("post","/llm/settings"),("post","/tts/settings"),("post","/llm/settings/test"),("get","/audio/orphans"),("post","/audio/orphans/purge")):
            args={"headers":user_hdr}; args.update({"json": {}} if method=="post" else {})
            assert getattr(c,method)(pre+route,**args).status_code==403, route
        assert c.post(pre+"/llm/settings/test",headers=hdr).json()["ok"] is False
        room=c.post(pre+"/live/rooms/manual",params={"room_id":"my-authorized-room","title":"测试房间"},headers=hdr)
        assert room.status_code==200,room.text
        rid=room.json()["id"]
        assert not c.get(pre+"/live/rooms",headers=user_hdr).json()
        assert "api_key_hint" not in c.get(pre+"/llm/settings",headers=hdr).json()
        # Full Word pipeline: on-disk background claim; read does not trigger work.
        doc=Document();doc.add_heading("欢迎语",level=1);doc.add_paragraph("大家好，欢迎来到直播间。")
        out=io.BytesIO();doc.save(out);mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        p=c.post(pre+"/scripts/import/word/jobs",headers=hdr,
               data={"room_id":str(rid),"template_id":"hotel_v1","idempotency_key":secrets.token_hex(12)},
               files={"file":("welcome.docx",out.getvalue(),mime)})
        assert p.status_code==202,p.text
        uri=pre+"/scripts/import/word/jobs/"+str(p.json()["job_id"])
        for _ in range(60):
            report=c.get(uri,headers=hdr).json()
            if report["stage"] in ("review","committable"): break
            time.sleep(.15)
        assert report["stage"] in ("review","committable") and report["items"],report.get("stage")
        assert c.get(uri,headers=user_hdr).status_code in (403,404)
        # An unauthenticated raw filename is not an audio credential; signed preview files are scoped.
        r=c.post(pre+"/audio/synthesize",headers=hdr,params={"text":"离线演练。"})
        assert r.status_code==200,r.text
        url=urlsplit(r.json()["url"]).path
        assert c.get(url).status_code==200
        assert c.get("/static/audio/"+url.rsplit("/",1)[-1]).status_code==404
        wrong=url.replace(url.split("/")[-2],"0"*64)
        assert c.get(wrong).status_code==404
        assert c.post(pre+"/audio/synthesize",headers=hdr,params={"text":"试听","preview":True}).status_code==409

if __name__ == "__main__":
    _exercise()
