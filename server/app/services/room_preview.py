"""Resolve only identifiers present in the input; never fetch a short link/web page."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, unquote, urlsplit

def valid_id(value: object) -> str | None:
    if not isinstance(value, str): return None
    s = value.strip()
    if not (1 <= len(s) <= 64) or not s[0].isalnum(): return None
    if not all(c.isalnum() or c in "_.:-" for c in s): return None
    return s

def resolve(text: str, *_):
    raw = str(text or "").strip()
    value = valid_id(raw)
    if value: return value
    for fragment in re.findall(r'https?://[^\s<>"【】（）]+', raw[:4096], flags=re.I):
        try:
            parsed = urlsplit(fragment.rstrip(".,，。；;！!"))
            if parsed.username or parsed.password or parsed.port is not None: continue
            host = (parsed.hostname or "").lower()
            path = unquote(parsed.path).strip("/")
            query = parse_qs(parsed.query, max_num_fields=40)
            if host == "live.douyin.com" and "/" not in path:
                value = valid_id(path)
            elif host in {"www.douyin.com","douyin.com","m.douyin.com"}:
                value = valid_id((query.get("live_web_rid") or query.get("webRid") or [None])[0])
                if not value and path.startswith("live/"): value = valid_id(path[5:])
            else: value = None
            if value: return value
        except (ValueError, UnicodeError): continue
    raise ValueError("未找到可用的直播间编号。请填写数据提供方给出的房间编号或包含该编号的直播长链接。")

def public_names(_room_id: str):
    # Existing labels are read from the user's own database by the caller.
    return "", ""
