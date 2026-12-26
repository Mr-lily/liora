"""Read original first-party pages, never treat a search snippet as a fact."""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import re
import socket
import ssl
from datetime import date
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx

from . import grounded_claims as gc

_MAX = 128 * 1024
_TOTAL_SECONDS = 1.8  # DNS + TLS + headers + all body chunks, not a per-read timer.
_MAX_ANSWERS = 32
_DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?[.])+[a-z]{2,24}")
_PATH = re.compile(r"/[A-Za-z0-9._~/-]*")
_V4_SPECIAL = (ipaddress.IPv4Network("192.0.0.0/24"), ipaddress.IPv4Network("192.88.99.0/24"))
_V6_UNICAST = ipaddress.IPv6Network("2000::/3")
_V6_SPECIAL = tuple(map(ipaddress.IPv6Network, (
    "2001::/23", "2001:db8::/32", "2002::/16", "3ffe::/16", "3fff::/20",
)))


def canonical(url):
    # Restrict the wire form to what the operator reviewed. No port, userinfo,
    # query (even empty), fragment, encoded separators, IRI, or path normalization.
    if not isinstance(url, str) or len(url) > 350 or not url.isascii():
        return False
    try:
        u = urlsplit(url)
        host = u.hostname or ""
        return (len(host) <= 253 and bool(_DOMAIN.fullmatch(host))
                and not host.endswith((".local", ".internal", ".localhost"))
                and url == "https://" + host + u.path and bool(_PATH.fullmatch(u.path))
                and "//" not in u.path and not {".", ".."}.intersection(u.path.split("/")))
    except ValueError:
        return False


def _public_ip(value):
    if not isinstance(value, str) or "%" in value:
        return None
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return None
    if (not ip.is_global or ip.is_loopback or ip.is_private or ip.is_link_local
            or ip.is_multicast or ip.is_unspecified or ip.is_reserved):
        return None
    if ip.version == 4 and any(ip in net for net in _V4_SPECIAL):
        return None
    if ip.version == 6 and (ip not in _V6_UNICAST or any(ip in net for net in _V6_SPECIAL)):
        return None  # No scoped, mapped, transition, documentation or translated addresses.
    return ip


async def _resolve(host):
    return await asyncio.get_running_loop().getaddrinfo(
        host + ".", 443, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM,
        proto=socket.IPPROTO_TCP,
    )


def _pin(rows):
    # Fail the entire answer set on any unknown or ineligible address.
    if not rows or len(rows) > _MAX_ANSWERS:
        return None
    first = None
    for row in rows:
        if not isinstance(row, tuple) or len(row) != 5:
            return None
        family, kind, protocol, _, addr = row
        if (family not in (socket.AF_INET, socket.AF_INET6) or kind != socket.SOCK_STREAM
                or protocol != socket.IPPROTO_TCP or not isinstance(addr, tuple)
                or len(addr) != (2 if family == socket.AF_INET else 4)
                or addr[1] != 443 or (family == socket.AF_INET6 and addr[2:] != (0, 0))):
            return None
        ip = _public_ip(addr[0])
        if ip is None or ip.version != (4 if family == socket.AF_INET else 6):
            return None
        if first is None:
            first = ip
    return first


class PageLines(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines, self.chunk, self.ignored = [], [], []

    def flush(self):
        t = gc.clean("".join(self.chunk))
        if t:
            self.lines.append(t)
        self.chunk = []

    def handle_starttag(self, tag, attrs):
        props = dict(attrs)
        style = (props.get("style") or "").replace(" ", "").lower()
        hidden = ("hidden" in props or props.get("aria-hidden")=="true" or
                  "display:none" in style or "visibility:hidden" in style)
        if self.ignored:
            if tag == self.ignored[-1]:
                self.ignored.append(tag)
            return
        if tag in {"script","style","template","noscript","head","svg","nav","footer","aside"} or hidden:
            if tag not in {"br","img","meta","input","link","hr","source","area","base","wbr"}:
                self.ignored.append(tag)
            return
        if not self.ignored and tag in {"p","div","li","tr","section","br","h1","h2"}:
            self.flush()

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored[-1]:
                self.ignored.pop()
            return
        if tag in {"p","div","li","tr","section","h1","h2"}:
            self.flush()

    def handle_data(self, data):
        if not self.ignored:
            self.chunk.append(data)


def _verified_connection(response, pin, hostname):
    stream = response.extensions.get("network_stream")
    info = getattr(stream, "get_extra_info", None)
    if not callable(info):
        return False
    peer, tls = info("server_addr"), info("ssl_object")
    context = getattr(tls, "context", None)
    return (isinstance(peer, tuple) and len(peer) in (2, 4) and peer[1] == 443
            and (len(peer) == 2 or peer[2:] == (0, 0)) and _public_ip(peer[0]) == pin
            and getattr(tls, "server_hostname", None) == hostname
            and getattr(context, "check_hostname", False) is True
            and getattr(context, "verify_mode", None) == ssl.CERT_REQUIRED)


async def fetch_original(url):
    # Caller matched this precise URL against a room-specific, approved roster.
    # The configured search provider is a separate client; its key, request and
    # cookies never go to the publisher.
    if not canonical(url):
        return None
    original = httpx.URL(url)
    try:
        async with asyncio.timeout(_TOTAL_SECONDS):
            pin = _pin(await _resolve(original.host))
            if pin is None:
                return None
            # No second DNS lookup of the origin: dial a numeric IP, but send the
            # reviewed hostname both as HTTP Host and as TLS SNI/verification name.
            wire_url = original.copy_with(host=str(pin))
            headers = {"Host": original.host, "Accept": "text/html", "Accept-Encoding": "identity"}
            async with httpx.AsyncClient(timeout=_TOTAL_SECONDS, verify=True, http2=False,
                                         follow_redirects=False, trust_env=False) as client:
                async with client.stream("GET", wire_url, headers=headers,
                                         extensions={"sni_hostname": original.host}) as r:
                    if (not _verified_connection(r, pin, original.host) or r.status_code != 200
                            or len(r.headers.get_list("content-type")) != 1
                            or r.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "text/html"
                            or r.headers.get("content-encoding", "identity").strip().lower() != "identity"):
                        return None
                    size = r.headers.get("content-length")
                    if size is not None and (not re.fullmatch(r"[0-9]{1,10}", size) or int(size) > _MAX):
                        return None
                    data = bytearray()
                    async for part in r.aiter_raw():
                        if len(part) > _MAX - len(data):
                            return None
                        data.extend(part)
                    return data.decode("utf-8-sig")
    except (TimeoutError, httpx.HTTPError, OSError, ValueError):
        return None


def current(row, today):
    try:
        return (row.get("approved") is True and
                date.fromisoformat(row["valid_from"]) <= today <= date.fromisoformat(row["valid_until"]))
    except (KeyError, TypeError, ValueError):
        return False


async def resolve_public(policy, facet, today, search, fetch):
    from .grounded_answer import Evidence

    name = policy.get("public_name", "")
    if (facet not in gc.PUBLIC or policy.get("public_name_confirmed") is not True
            or name != policy.get("entity") or not isinstance(name, str) or not re.fullmatch(r"[\u4e00-\u9fffA-Za-z ]{2,32}", name)
            or gc._PRIVACY.search(name)):
        return [], "unverified_public_entity"
    # Approval binds the original authority, exact property/branch, topic and review window.
    sources = {s["url"]: s for s in policy.get("official_pages", []) if isinstance(s, dict)
               and current(s, today) and s.get("entity") == name and facet in s.get("facets", [])
               and canonical(s.get("url")) and s.get("kind") in {"operator","authority"}}
    if not sources or not search.enabled():
        return [], "no_approved_source"
    hits = await search.search(f"{name} {gc.LABELS[facet]}", limit=4)
    found, seen = [], set()
    for hit in hits[:4]:
        url = getattr(hit,"url","")
        if url not in sources or url in seen:
            continue
        seen.add(url)
        page = await fetch(url)
        if not isinstance(page, str) or len(page) > _MAX:
            return [], "original_unavailable"
        parser = PageLines()
        parser.feed(page)
        parser.close()
        parser.flush()
        cue = r"开业|开张" if facet == "opening" else r"装修|翻新"
        disputed = r"有误|不准确|待核实|待确认|已作废|已撤回|不再适用|正在核实"
        if any(re.search(rf"(?:日期|时间|上述|以上|本页|该信息|{cue}).{{0,12}}(?:{disputed})", line)
               for line in parser.lines):
            return [], "disputed_original"
        for line in parser.lines:
            if not line.startswith(name) or not re.search(cue, line):
                continue
            # Parse the entire line, not a convenient excerpt of a conditional/instruction.
            claim = gc.parse_claim(facet, line, entity=name)
            if claim is None:
                return [], "ambiguous_official_statement"
            # Narrative of a future opening is not a confirmed past opening.
            if not gc.dated_claim_is_possible(claim,today):
                return [], "future_official_statement"
            rev = hashlib.sha256(page.encode()).hexdigest()[:20]
            found.append(Evidence(claim, line, "web", url, rev, sources[url]["valid_until"]))
    return found, "official" if found else "no_first_party_fact"
