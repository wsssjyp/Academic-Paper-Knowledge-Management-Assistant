"""Cookie-session authentication endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.v2.auth import (
    clear_session_cookie,
    get_current_user,
    hash_password,
    issue_session,
    set_session_cookie,
    token_digest,
    verify_password,
)
from app.v2.db import get_session
from app.v2.models import User
from app.v2.repositories.auth import auth_repository
from app.v2.schemas import AuthLogin, AuthRegister, AuthUserResponse

router = APIRouter(prefix="/api/v2/auth", tags=["auth"])


def _user_response(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
    }


@router.post("/register", response_model=AuthUserResponse, status_code=201)
async def register(
    payload: AuthRegister,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    existing = await auth_repository.get_user_by_username(
        session,
        payload.username,
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="Username already exists")
    user = await auth_repository.create_user(
        session,
        username=payload.username,
        password_hash=hash_password(payload.password),
        display_name=payload.display_name,
    )
    token = await issue_session(session, user_id=user.id)
    set_session_cookie(response, token)
    return _user_response(user)


@router.post("/login", response_model=AuthUserResponse)
async def login(
    payload: AuthLogin,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await auth_repository.get_user_by_username(
        session,
        payload.username,
    )
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid username or password")
    token = await issue_session(session, user_id=user.id)
    set_session_cookie(response, token)
    return _user_response(user)


@router.get("/me", response_model=AuthUserResponse)
async def me(current_user: User = Depends(get_current_user)) -> dict:
    return _user_response(current_user)


@router.post("/logout")
async def logout(
    response: Response,
    session: AsyncSession = Depends(get_session),
    token: str | None = Cookie(
        default=None,
        alias=settings.auth_cookie_name,
    ),
) -> dict:
    if token:
        await auth_repository.revoke_session(session, token_digest(token))
    clear_session_cookie(response)
    return {"status": "logged_out"}
