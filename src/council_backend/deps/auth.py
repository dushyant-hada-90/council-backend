"""FastAPI auth dependencies.
Verifies Supabase JWT for registered users; signs/verifies guest meeting tokens.
Used by api/v1 routes and ws/handler.py.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, Header, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from council_backend.deps.db import get_supabase
from council_backend.settings import get_settings

_bearer = HTTPBearer(auto_error=False)


@dataclass
class AuthUser:
    id: str
    email: str | None = None


@dataclass
class GuestTokenPayload:
    type: str
    meeting_id: str
    guest_session_id: str


async def get_optional_user(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> AuthUser | None:
    if not creds or not creds.credentials:
        return None
    return await verify_supabase_jwt(creds.credentials)


async def require_user(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> AuthUser:
    user = await get_optional_user(creds)
    if not user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return user


async def verify_supabase_jwt(token: str) -> AuthUser | None:
    sb = get_supabase()
    try:
        response = sb.auth.get_user(token)
        user = response.user
        if user is None:
            return None
        return AuthUser(id=str(user.id), email=user.email)
    except Exception:
        return None


def sign_guest_token(meeting_id: str, guest_session_id: str) -> str:
    settings = get_settings()
    payload = {
        "type": "guest",
        "meetingId": meeting_id,
        "guestSessionId": guest_session_id,
        "exp": datetime.now(UTC) + timedelta(hours=24),
        "iat": datetime.now(UTC),
    }
    return jwt.encode(payload, settings.auth_secret, algorithm="HS256")


def verify_guest_token(token: str) -> GuestTokenPayload | None:
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.auth_secret, algorithms=["HS256"])
        if payload.get("type") != "guest":
            return None
        meeting_id = payload.get("meetingId")
        guest_session_id = payload.get("guestSessionId")
        if not isinstance(meeting_id, str) or not isinstance(guest_session_id, str):
            return None
        return GuestTokenPayload("guest", meeting_id, guest_session_id)
    except jwt.PyJWTError:
        return None


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    real_ip = request.headers.get("x-real-ip")
    if real_ip:
        return real_ip.strip()
    if request.client:
        return request.client.host
    return "unknown"


def get_guest_session_header(
    x_guest_session_id: Annotated[str | None, Header(alias="X-Guest-Session-Id")] = None,
) -> str | None:
    if not x_guest_session_id:
        return None
    try:
        uuid.UUID(x_guest_session_id)
        return x_guest_session_id
    except ValueError:
        return None


def get_guest_fingerprint(
    x_guest_fingerprint: Annotated[str | None, Header(alias="X-Guest-Fingerprint")] = None,
) -> str | None:
    return x_guest_fingerprint
