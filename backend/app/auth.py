"""Password hashing, server-side sessions, and request authentication."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from fastapi import Cookie, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_session, session_scope
from app.models.orm import User
from app.repositories.auth import auth_repository
from app.repositories.conversation import conversation_repository

PBKDF2_ITERATIONS = 390_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
    )
    return "$".join(
        (
            "pbkdf2_sha256",
            str(PBKDF2_ITERATIONS),
            base64.urlsafe_b64encode(salt).decode("ascii"),
            base64.urlsafe_b64encode(digest).decode("ascii"),
        )
    )


def verify_password(password: str, encoded: str | None) -> bool:
    if not encoded:
        return False
    try:
        algorithm, iterations, salt_text, digest_text = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        salt = base64.urlsafe_b64decode(salt_text.encode("ascii"))
        expected = base64.urlsafe_b64decode(digest_text.encode("ascii"))
        actual = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt,
            int(iterations),
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def issue_session(
    session: AsyncSession,
    *,
    user_id: str,
) -> str:
    token = secrets.token_urlsafe(48)
    await auth_repository.create_session(
        session,
        user_id=user_id,
        token_hash=token_digest(token),
        ttl_seconds=settings.auth_session_ttl_seconds,
    )
    return token


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=token,
        max_age=max(1, settings.auth_session_ttl_seconds),
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=settings.auth_cookie_name,
        path="/",
        secure=settings.auth_cookie_secure,
        httponly=True,
        samesite="lax",
    )


async def get_current_user(
    session: AsyncSession = Depends(get_session),
    token: str | None = Cookie(
        default=None,
        alias=settings.auth_cookie_name,
    ),
) -> User:
    if token:
        auth_session = await auth_repository.get_session_by_token_hash(
            session,
            token_digest(token),
        )
        if auth_session is not None:
            user = await auth_repository.get_user(session, auth_session.user_id)
            if user is not None:
                return user

    if settings.allow_anonymous_default_user:
        try:
            return await conversation_repository.ensure_user(
                session,
                "default_user",
            )
        except Exception:
            return User(
                id="default_user",
                display_name="Default User",
                username=None,
                password_hash=None,
            )

    raise HTTPException(
        status_code=401,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Cookie"},
    )


async def get_stream_user(
    token: str | None = Cookie(default=None, alias=settings.auth_cookie_name),
) -> User:
    """Release the authentication transaction before an SSE response starts."""
    async with session_scope() as session:
        return await get_current_user(session=session, token=token)
