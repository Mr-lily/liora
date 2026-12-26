"""Opaque, file-scoped playback links for media elements that cannot send auth headers.

A synthesized file is shared only by possession of its signed URL. Never embed an
account bearer token. Rotating the instance signing key invalidates all old media links.
"""
from __future__ import annotations

import hashlib
import hmac
import re

from ..core.config import jwt_signing_secret

_FILENAME = re.compile(r"[a-f0-9]{12,128}[.](?:mp3|wav|aac|m4a|ogg|opus|pcm|flac)", re.ASCII)


def _tag(name: str) -> str:
    return hmac.new(jwt_signing_secret().encode(), ("liora:audio:v1:" + name).encode(), hashlib.sha256).hexdigest()


def media_url(base: str, name: str) -> str:
    if not _FILENAME.fullmatch(name):
        raise ValueError("invalid audio file name")
    return f"{base.rstrip('/')}/static/audio/{_tag(name)}/{name}"


def authorized(tag: str, name: str) -> bool:
    return bool(_FILENAME.fullmatch(name) and len(tag) == 64 and tag.isascii() and hmac.compare_digest(tag, _tag(name)))
