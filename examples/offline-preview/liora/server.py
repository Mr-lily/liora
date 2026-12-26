"""Local rehearsal only. No outbound calls and no production deployment mode."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from secrets import token_urlsafe, compare_digest
from threading import BoundedSemaphore
from urllib.parse import urlsplit

from .preview import MAX_DOCUMENT_BYTES, preview_doc
from .word_v2.docx_reader import DocxSecurityError
from .workspace import Workspace

ASSETS = Path(__file__).parent / "web"
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "application/javascript; charset=utf-8"), "/style.css": ("style.css", "text/css; charset=utf-8")}
JSON_LIMIT = 8192


class LocalHTTP(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port=0):
        self.state = Workspace()
        self.ui_token = token_urlsafe(24)
        self.word_slots = BoundedSemaphore(1)
        super().__init__(("127.0.0.1", port), Handler)


class Handler(BaseHTTPRequestHandler):
    server_version = "LioraPreview"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass  # No content or path logs are stored.

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def packet(self, status, content, mime="application/json; charset=utf-8"):
        body = content if isinstance(content, bytes) else json.dumps(content, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; connect-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def do_GET(self):
        if not self.local():
            return self.packet(403, {"error": "仅允许本机访问。"})
        route = urlsplit(self.path).path
        if route == "/healthz":
            return self.packet(200, {"status":"ok","mode":"local-offline","audio":"mock"})
        if route == "/api/bootstrap":
            return self.packet(200, {"token": self.server.ui_token})
        if route in STATIC:
            filename, mime = STATIC[route]
            return self.packet(200, (ASSETS / filename).read_bytes(), mime)
        return self.packet(404, {"error": "没有此页面。"})

    def do_POST(self):
        if (not self.local() or self.headers.get("Origin") != "http://" + self.headers.get("Host", "") or
                not compare_digest(self.headers.get("X-Liora-Session", "").encode(), self.server.ui_token.encode())):
            return self.packet(403, {"error":"请从当前本机页面操作。"})
        path = urlsplit(self.path).path
        is_word = path == "/api/preview"
        if not is_word and path not in {"/api/state", "/api/script", "/api/faq", "/api/ask", "/api/rehearse"}:
            return self.packet(404, {"error":"没有此操作。"})
        maximum = MAX_DOCUMENT_BYTES if is_word else JSON_LIMIT
        content_type = self.headers.get("Content-Type","").split(";")[0]
        if content_type != ("application/octet-stream" if is_word else "application/json"):
            return self.packet(415, {"error": "不支持此格式。"})
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            length = -1
        if not 0 < length <= maximum:
            return self.packet(413, {"error": "数据为空或超出本地演示限制。"})
        acquired = False
        try:
            if is_word:
                acquired = self.server.word_slots.acquire(blocking=False)
                if not acquired:
                    return self.packet(429, {"error":"正在解析另一份文档，请稍后再试。"})
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError()
            if is_word:
                result = preview_doc(body, self.headers.get("X-Liora-Template","hotel_v1"))
            else:
                obj = json.loads(body)
                if not isinstance(obj, dict): raise ValueError()
                ws = self.server.state
                if path == "/api/rehearse":
                    result = ws.rehearsal(obj["body"])
                elif path == "/api/script":
                    result = ws.add_script(obj["room"], obj["shared"], obj["body"])
                elif path == "/api/faq":
                    result = ws.add_faq(obj["room"], obj["shared"], obj["question"], obj["answer"], obj["reviewed"])
                elif path == "/api/ask":
                    result = ws.ask(obj["room"], obj["shared"], obj["question"])
                else:
                    result = ws.state(obj["room"], obj["shared"])
        except ModuleNotFoundError:
            return self.packet(503, {"error":"Word 预览需要先安装 requirements-word.txt。"})
        except (KeyError, ValueError, TypeError, UnicodeError, RecursionError, TimeoutError, DocxSecurityError):
            return self.packet(400, {"error":"请检查字段或文档格式；未写入话术库。"})
        except Exception:
            return self.packet(422, {"error":"本次无法解析；未写入话术库。"})
        finally:
            if acquired:
                self.server.word_slots.release()
        return self.packet(200, result)


def serve(port):
    if not 1 <= port <= 65535:
        raise SystemExit("端口必须在 1 到 65535 之间。")
    with LocalHTTP(port) as server:
        print(f"本地离线预演：http://127.0.0.1:{port}/ （Ctrl+C 退出）", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
