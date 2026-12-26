"""Browser acceptance: use only this checkout, a private temporary profile/DB and loopback.
Run with server dependencies installed: python scripts/test_console.py
Set CHROME_BIN if Chrome/Chromium/Edge is installed in a nonstandard location.
Independent of live services, hosted infrastructure, any local user profile, and production data.
"""
from __future__ import annotations
import contextlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, ProxyHandler, build_opener
from websockets.sync.client import connect
from docx import Document

ROOT = Path(__file__).resolve().parents[1]
HTTP = build_opener(ProxyHandler({}))


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def retry(label, func, timeout=14):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            result = func()
            if result:
                return result
        except (OSError, RuntimeError, KeyError, ValueError):
            pass
        time.sleep(.12)
    raise AssertionError("Timeout: " + label)


def chrome_path():
    paths = [os.environ.get("CHROME_BIN"), shutil.which("chromium"),
             shutil.which("chromium-browser"), shutil.which("google-chrome"),
             "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    for prefix in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if prefix:
            paths.extend(str(Path(prefix) / suffix) for suffix in
                         ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"))
    return next((str(x) for x in paths if x and Path(x).is_file()), None)


class Browser:
    def __init__(self, conn, origin):
        self.conn = conn
        self.count = 0
        self.origin = origin
        self.bad_hosts = set()
        self.errors = []
        self.http_errors = []

    def request(self, method, **params):
        self.count += 1
        rid = self.count
        self.conn.send(json.dumps({"id": rid, "method": method, "params": params}))
        while True:
            msg = json.loads(self.conn.recv(timeout=6))
            if msg.get("id") == rid:
                if "error" in msg:
                    raise RuntimeError("Browser rejected " + method + ": " + str(msg["error"]["message"])[:80])
                return msg.get("result", {})
            event, payload = msg.get("method"), msg.get("params", {})
            if event == "Network.requestWillBeSent":
                url = urlsplit(payload["request"]["url"])
                if url.scheme in {"http", "https", "ws", "wss"} and url.netloc != self.origin:
                    self.bad_hosts.add(url.hostname or "?")
            elif event == "Runtime.exceptionThrown":
                self.errors.append(payload["exceptionDetails"].get("text", "script error"))
            elif event == "Network.responseReceived":
                response = payload["response"]
                if response["status"] >= 400 and response["url"].startswith("http://" + self.origin + "/api/"):
                    self.http_errors.append((urlsplit(response["url"]).path, response["status"]))

    def js(self, expression):
        result = self.request("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=False)
        if result.get("exceptionDetails"):
            raise RuntimeError("Page rejected a test assertion")
        return result["result"].get("value")

    def click(self, selector):
        sel = json.dumps(selector)
        try:
            xy = retry("click " + selector, lambda: self.js(
                "(()=>{const e=document.querySelector(" + sel + ");if(!e||e.disabled||e.closest('[hidden]'))return null;"
                "e.scrollIntoView({block:'center',inline:'center',behavior:'instant'});"
                "const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;"
                "if(!(r.width&&r.height)||!e.contains(document.elementFromPoint(x,y)))return null;return[x,y]})()"))
        except AssertionError:
            print("Browser at:", self.js("location.pathname"), "target:", self.js("document.querySelector("+sel+")?.outerHTML?.split(\" value=\")[0]?.slice(0,90)"), "page:", self.js("document.body.innerText.slice(0,130)"), "JS errors:",self.errors,"HTTP errors:",self.http_errors,flush=True)
            raise
        for typ in ["mousePressed", "mouseReleased"]:
            self.request("Input.dispatchMouseEvent", type=typ, x=xy[0], y=xy[1], button="left", clickCount=1)

    def fill(self, selector, text):
        self.click(selector)
        self.request("Input.dispatchKeyEvent", type="keyDown", key="a", code="KeyA", modifiers=2,
                     windowsVirtualKeyCode=65)
        self.request("Input.dispatchKeyEvent", type="keyUp", key="a", code="KeyA", modifiers=2,
                     windowsVirtualKeyCode=65)
        self.request("Input.insertText", text=text)

    def select(self, css, value):
        assert self.js("(()=>{const e=document.querySelector("+json.dumps(css)+");"
                       "e.value="+json.dumps(str(value))+";e.dispatchEvent(new Event('change',{bubbles:true}));"
                       "return e.value==="+json.dumps(str(value))+"})()"), "Cannot select requested item"

    def wait(self, label, expr, timeout=14):
        return retry(label, lambda: self.js(expr), timeout)


def main():
    exe = chrome_path()
    assert exe, "Chrome, Chromium or Edge is required (or set CHROME_BIN)"
    base = "http://127.0.0.1:" + str(port())
    phone, password = "10000000001", secrets.token_urlsafe(20)
    secondary, ordinary_password = "10000000002", secrets.token_urlsafe(20)
    done = []

    def passed(message):
        done.append(message)
        print("PASS:", message, flush=True)

    with tempfile.TemporaryDirectory(prefix="liora-ui-") as tmp:
        temp = Path(tmp)
        profile = temp / "browser"
        data = temp / "state"
        data.mkdir()
        db = data / "test.db"
        env = os.environ.copy()
        env.update({
            "DATA_ROOT": str(data), "DATABASE_URL": "sqlite:///" + db.as_posix(),
            "HOST": "127.0.0.1", "PORT": base.rsplit(":",1)[1], "PUBLIC_BASE_URL": base,
            "AUDIO_PUBLIC_BASE_URL": base, "BOOTSTRAP_ADMIN_PHONE": phone, "BOOTSTRAP_ADMIN_PASSWORD": password,
            "LLM_PROVIDER": "mock", "LLM_API_KEY": "", "TTS_PROVIDER": "mock", "TTS_API_KEY": "",
            "TTS_FALLBACK_PROVIDER":"mock", "WEBSEARCH_PROVIDER":"none", "DANMAKU_WEBSEARCH":"false",
            "PLATFORM_PROVIDER":"local", "DANMAKU_SOURCE":"manual", "DANMAKU_GROUNDED_ROLLOUT":"[]",
            "WORD_IMPORT_V2_ENABLED":"false", "WORD_IMPORT_V2_PAID_ENABLED":"false",
            "WORD_IMPORT_V2_FAQ_EXPORT_ENABLED":"false", "PYTHONDONTWRITEBYTECODE":"1", "PYTHONUTF8":"1",
            "RATE_LIMIT_PER_MINUTE":"6000", "HTTP_PROXY":"http://127.0.0.1:9", "HTTPS_PROXY":"http://127.0.0.1:9",
            "NO_PROXY":"127.0.0.1,localhost", "no_proxy":"127.0.0.1,localhost"})
        # Demo fixtures are generated from scratch; the test does not ship or read a customer document.
        doc = Document()
        doc.add_paragraph("欢迎来到示范工作台，这份导入稿只用于本地联调。")
        fixture = temp / "fixture.docx"
        doc.save(fixture)
        serve = subprocess.Popen([sys.executable, "run.py"], cwd=ROOT/"server", env=env,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        chrome = None
        try:
            retry("local server started",lambda: serve.poll() is None and
                  json.load(HTTP.open(base + "/health", timeout=1)).get("status")=="ok",22)
            # Provision a second, non-admin user through the local CLI in the same temporary DB.
            # Secrets are generated for this run and sent through stdin, never as command-line arguments.
            setup = ("import json,sys,getpass,manage; from unittest.mock import patch;"
                     "u,p=json.load(sys.stdin);sys.argv=['manage.py','add-user'];"
                     "a=patch('builtins.input',return_value=u);b=patch.object(getpass,'getpass',return_value=p);"
                     "a.start();b.start();manage.main()")
            subprocess.run([sys.executable,"-c",setup],cwd=ROOT/"server",env=env,
                           input=json.dumps([secondary,ordinary_password]),text=True,check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
            chrome = subprocess.Popen([exe, "--headless=new", "--disable-gpu", "--mute-audio",
                "--window-size=1440,950", "--no-first-run", "--disable-sync", "--disable-extensions",
                "--disable-background-networking", "--disable-component-update", "--disable-default-apps",
                "--disable-features=MediaRouter,OptimizationHints,Translate", "--autoplay-policy=no-user-gesture-required",
                "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=127.0.0.1;localhost",
                "--remote-debugging-address=127.0.0.1","--remote-debugging-port=0",
                "--user-data-dir="+str(profile),"about:blank"], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            active = profile/"DevToolsActivePort"
            cport = retry("ephemeral Chromium ready", lambda: active.is_file() and active.read_text().splitlines()[0])
            targets = json.load(HTTP.open("http://127.0.0.1:"+cport+"/json/list",timeout=3))
            target = next(t for t in targets if t["type"] == "page")
            with connect(target["webSocketDebuggerUrl"], proxy=None, open_timeout=4) as conn:
                c = Browser(conn, urlsplit(base).netloc)
                for domain in ["Page","Runtime","Network","DOM"]:
                    c.request(domain + ".enable")
                # Native confirmation dialogs are accepted only inside this test's fresh, local tab.
                c.request("Page.addScriptToEvaluateOnNewDocument",source="window.confirm=()=>true;")
                c.request("Page.navigate",url=base+"/api/v1/console")
                c.fill("#phone",phone)
                c.fill("#password",password)
                c.click("#loginForm button[type=submit]")
                c.wait("real account login","!document.querySelector('#app').hidden && !!document.querySelector('#who').textContent")
                passed("web login via isolated account")
                c.click("button[data-tab=rooms]")
                room = "demo-"+secrets.token_hex(3)
                c.fill("#roomUrl",room); c.fill("#roomRemark","自建联调房间"); c.click("#btnAddRoom")
                c.wait("room stored","document.querySelector('#roomBody').innerText.includes("+json.dumps(room)+")")
                passed("register own external room identifier and account-local label")
                c.click("button[data-tab=scripts]")
                c.click("button[data-jump=scriptNew]")
                rid = c.wait("room in script selector","[...document.querySelector('#scRoom').options].find(o=>o.text.includes('自建联调房间'))?.value")
                c.select("#scRoom",rid)
                talk="这是本地测试用的主播开场白，欢迎来到这个独立工作台。"
                c.fill("#scText",talk);c.click("#btnAddScript")
                c.wait("saved manual script","document.querySelector('#scText').value===''")
                passed("write a room-scoped script")
                c.click("button[data-jump=scriptImport]")
                c.select("#impRoom",rid)
                docnode=c.request("DOM.getDocument")["root"]["nodeId"]
                filenode=c.request("DOM.querySelector",nodeId=docnode,selector="#impFile")["nodeId"]
                c.request("DOM.setFileInputFiles",nodeId=filenode,files=[str(fixture)])
                c.click("#btnImpParse")
                c.wait("preview from actual DOCX","!document.querySelector('#impBox').hidden && document.querySelector('#impList').textContent.includes('联调')")
                c.click("#btnImpCommit")
                c.wait("import committed","document.querySelector('#impBox').hidden")
                passed("upload generated DOCX, inspect preview and commit selection")
                c.click("button[data-tab=live]"); c.click("#btnNewTask")
                c.fill("#newTaskName","自建联调任务");c.select("#newTaskRoom",rid); c.click("#btnCreateTask")
                c.wait("pending task", "document.querySelector('#stageTitle').textContent==='自建联调任务' && !document.querySelector('#btnStart').disabled")
                tid = int(c.js("document.querySelector('#taskSelect').value"))
                c.click("#btnStart")
                c.wait("started task","!document.querySelector('#btnPause').hidden")
                passed("create task and start distinct from event intake")
                c.click("#btnGoLive")
                c.wait("inbox ready","!document.querySelector('#btnEventKey').hidden")
                assert not c.js("document.querySelector('#captureStatus').textContent.includes('已收到')")
                c.click("#btnEventKey")
                c.wait("scoped event credential","document.querySelector('#eventKeyDialog').open && !!document.querySelector('#evtToken').value")
                hook = c.js("document.querySelector('#evtUrl').value")
                key = c.js("document.querySelector('#evtToken').value")
                assert hook==base+f"/api/v1/live/tasks/{tid}/events" and key
                assert c.js("document.querySelector('#evtRoom').value")==room
                c.click("#btnCloseKey")
                c.wait("hidden credential is erased","document.querySelector('#evtToken').value===''")
                event={"room_id":room,"items":[{"event_id":"test-ui-1","msg_type":"chat","content":"这是授权事件","nickname":"测试观众"}]}
                def send_event():
                    req=Request(hook,json.dumps(event).encode(),{"Content-Type":"application/json","X-Liora-Event-Token":key})
                    return json.load(HTTP.open(req, timeout=4))
                assert send_event()["accepted"]==1
                again=send_event()
                assert again["accepted"]==0 and again["duplicated"]==1
                c.wait("hook shown as real event","document.querySelector('#captureStatus').textContent.includes('已收到')",18)
                c.wait("actual websocket event visible","document.querySelector('#feed').innerText.includes('这是授权事件')",18)
                passed("issue ephemeral event key, external push flows to the real workbench, repeat deduplicates")
                c.click("#soundDrawer > summary"); c.click("#btnPhoneListen")
                listen_url = c.js("document.querySelector('#phoneListenUrl').value")
                assert listen_url == base + "/api/v1/listen?tid=" + str(tid)
                passed("companion link contains a task id, no account credential")
                c.click("#btnEndLive")
                c.wait("event intake stopped","!document.querySelector('#btnGoLive').hidden")
                try:
                    send_event()
                    raise AssertionError("Stopped intake still accepted an event")
                except HTTPError as ex:
                    assert ex.code in (401,403,404,409,410)
                c.click("#btnPause"); c.wait("paused","!document.querySelector('#btnResume').hidden")
                c.click("#btnResume"); c.wait("resumed","!document.querySelector('#btnPause').hidden")
                c.click("#btnStop"); c.wait("stopped","!document.querySelector('#btnReview').hidden")
                passed("stop revokes event credential; pause, resume and end playback")
                c.click("button[data-tab=settings]")
                c.wait("administrator model settings visible","!document.querySelector('#llmAdmin').hidden")
                assert not c.js("!!document.querySelector('#llmApiKey')")
                c.click("#btnTtsPreview")
                c.wait("mock explicit","document.querySelector('#ttsPreviewMsg').textContent.includes('静音')")
                passed("voice preview reports mock honestly, no provider credential input in browser")
                c.click("#btnLogout")
                c.wait("logout","!document.querySelector('#login').hidden && !localStorage.getItem('ailive_token')")
                c.fill("#phone", secondary); c.fill("#password", ordinary_password); c.click("#loginForm button[type=submit]")
                c.wait("ordinary user", "document.querySelector('#who').textContent.includes("+json.dumps(secondary)+")")
                c.wait("empty task list", "document.querySelector('#stageTitle').textContent.includes('添加你的直播间')")
                assert "自建联调任务" not in c.js("document.querySelector('#taskSelect').textContent")
                c.click("button[data-tab=settings]")
                assert c.js("document.querySelector('#llmAdmin').hidden && document.querySelector('#btnApplyVoice').hidden")
                passed("a second account sees neither the first account’s work nor administrator controls")
                assert not c.errors, "Uncaught page event: "+str(c.errors)
                assert not c.bad_hosts, "Unexpected non-local request hosts: "+str(c.bad_hosts)
                assert not c.http_errors, "Unexpected API responses: "+str(c.http_errors)
                passed("no uncaught JS, unplanned API errors or page network requests outside this instance")
        finally:
            if chrome:
                chrome.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired): chrome.wait(4)
                if chrome.poll() is None: chrome.kill(); chrome.wait()
            serve.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired): serve.wait(4)
            if serve.poll() is None: serve.kill();serve.wait()
    print(str(len(done))+" checks passed.",flush=True)


if __name__ == "__main__":
    main()
