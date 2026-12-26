from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, Header, HTTPException, status
from fastapi.security.utils import get_authorization_scheme_param
from jose import JWTError, jwt  # type: ignore
from pydantic import BaseModel
from sqlmodel import Session

from ..core.config import Settings, get_settings, jwt_signing_secret
from ..db.session import get_session
from ..models import User


class TokenPair(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


def _new_salt() -> str:
    return secrets.token_hex(16)


def hash_password(raw: str, salt: str) -> str:
    """PBKDF2-HMAC-SHA256，120k 轮；salt 存库，不使用明文。"""
    return hashlib.pbkdf2_hmac("sha256", raw.encode(), salt.encode(), 120_000).hex()


def verify_password(raw: str, salt: str, hashed: str) -> bool:
    return hmac.compare_digest(hash_password(raw, salt), hashed)


def new_password_record(raw: str) -> tuple[str, str]:
    salt = _new_salt()
    return salt, hash_password(raw, salt)


def create_access_token(user_id: int, settings: Settings) -> TokenPair:
    now = datetime.now(timezone.utc)
    exp = now + timedelta(minutes=settings.access_token_expire_minutes)
    payload: dict[str, Any] = {"sub": str(user_id), "iat": int(now.timestamp()), "exp": int(exp.timestamp())}
    token = jwt.encode(payload, jwt_signing_secret(), algorithm=settings.jwt_algorithm)
    return TokenPair(access_token=token, expires_in=settings.access_token_expire_minutes * 60)


def _bearer_token(credentials: str | None) -> str | None:
    if not credentials:
        return None
    scheme, param = get_authorization_scheme_param(credentials)
    if scheme.lower() != "bearer":
        return None
    return param


def get_current_user(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_session),
) -> User:
    token = _bearer_token(authorization)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "缺少访问令牌")
    try:
        payload = jwt.decode(token, jwt_signing_secret(), algorithms=[settings.jwt_algorithm])
    except JWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "访问令牌无效或已过期") from exc
    user_id_raw = payload.get("sub")
    if not user_id_raw:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "访问令牌缺少用户标识")
    user = session.get(User, int(user_id_raw))
    if not user or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "用户不存在")
    return user

def get_operator(user: User = Depends(get_current_user)) -> User:
    """The locally bootstrapped owner is the only instance operator."""
    if user.id != 1 or not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "仅实例管理员可操作")
    return user
