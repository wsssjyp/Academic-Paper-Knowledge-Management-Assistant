"""Immutable user skill releases and recoverable project activation journals."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.orm import APP_SCHEMA, Base, new_id, utcnow


class WorkspaceSkill(Base):
    __tablename__ = "workspace_skills"
    __table_args__ = (UniqueConstraint("user_id", "name", "version", name="uq_workspace_skill_release"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    version: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(32), default="draft")
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProjectSkillBinding(Base):
    __tablename__ = "project_skill_bindings"
    __table_args__ = (UniqueConstraint("project_id", "name", name="uq_project_skill_name"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey(f"{APP_SCHEMA}.workspace_projects.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(80))
    skill_id: Mapped[str | None] = mapped_column(String(36), ForeignKey(f"{APP_SCHEMA}.workspace_skills.id"), nullable=True)
    history: Mapped[list[str]] = mapped_column(JSONB, default=list)
    pending_operation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class SkillSyncOperation(Base):
    __tablename__ = "skill_sync_operations"
    __table_args__ = {"schema": APP_SCHEMA}
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(80))
    skill_id: Mapped[str] = mapped_column(String(36))
    previous_skill_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="prepared")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
