"""Persistence operations for users and server-side auth sessions."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.orm import AuthSession, User, new_id


class AuthRepository:
    async def get_user(self, session: AsyncSession, user_id: str) -> User | None:
        return await session.get(User, user_id)

    async def get_user_by_username(
        self,
        session: AsyncSession,
        username: str,
    ) -> User | None:
        result = await session.execute(
            select(User).where(User.username == username)
        )
        return result.scalar_one_or_none()

    async def create_user(
        self,
        session: AsyncSession,
        *,
        username: str,
        password_hash: str,
        display_name: str = "",
    ) -> User:
        user = User(
            id=new_id(),
            username=username,
            password_hash=password_hash,
            display_name=display_name or username,
        )
        session.add(user)
        await session.flush()
        return user

    async def create_session(
        self,
        session: AsyncSession,
        *,
        user_id: str,
        token_hash: str,
        ttl_seconds: int,
    ) -> AuthSession:
        auth_session = AuthSession(
            user_id=user_id,
            token_hash=token_hash,
            expires_at=datetime.now(timezone.utc)
            + timedelta(seconds=max(1, ttl_seconds)),
        )
        session.add(auth_session)
        await session.flush()
        return auth_session

    async def get_session_by_token_hash(
        self,
        session: AsyncSession,
        token_hash: str,
    ) -> AuthSession | None:
        result = await session.execute(
            select(AuthSession).where(
                AuthSession.token_hash == token_hash,
                AuthSession.revoked_at.is_(None),
            )
        )
        auth_session = result.scalar_one_or_none()
        if auth_session is None:
            return None
        if auth_session.expires_at <= datetime.now(timezone.utc):
            return None
        return auth_session

    async def revoke_session(
        self,
        session: AsyncSession,
        token_hash: str,
    ) -> None:
        auth_session = await self.get_session_by_token_hash(session, token_hash)
        if auth_session is not None:
            auth_session.revoked_at = datetime.now(timezone.utc)
            await session.flush()


auth_repository = AuthRepository()
