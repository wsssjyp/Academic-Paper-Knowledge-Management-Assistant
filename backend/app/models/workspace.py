"""Persistent writing projects; JSON snapshots are immutable after insertion."""
from typing import Any
from datetime import datetime
from sqlalchemy import String, Text, ForeignKey, DateTime, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.models.orm import Base, APP_SCHEMA, new_id, utcnow

class WorkspaceProject(Base):
    __tablename__ = "workspace_projects"
    __table_args__ = {"schema": APP_SCHEMA}
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    template_version: Mapped[str] = mapped_column(String(80), default="generic-xelatex-v1")
    current_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

class WorkspaceVersion(Base):
    __tablename__ = "workspace_versions"
    __table_args__ = {"schema": APP_SCHEMA}
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.workspace_projects.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    reason: Mapped[str] = mapped_column(String(80))
    files: Mapped[dict[str, Any]] = mapped_column(JSONB)
    missing_facts: Mapped[list[str]] = mapped_column(JSONB, default=list)
    source_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    assets: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    main_file: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

class WorkspaceMaterial(Base):
    __tablename__ = "workspace_materials"
    __table_args__ = {"schema": APP_SCHEMA}
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.workspace_projects.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(300))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

class WorkspaceSource(Base):
    __tablename__ = "workspace_sources"
    __table_args__ = (UniqueConstraint("project_id", "paper_id", name="uq_workspace_source"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.workspace_projects.id", ondelete="CASCADE"), index=True)
    paper_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.papers.paper_id"))
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

class WorkspaceCandidate(Base):
    __tablename__ = "workspace_candidates"
    __table_args__ = {"schema": APP_SCHEMA}
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.workspace_projects.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    base_version_id: Mapped[str] = mapped_column(String(36))
    path: Mapped[str] = mapped_column(String(300))
    content: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    missing_facts: Mapped[list[str]] = mapped_column(JSONB, default=list)
    source_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

class WorkspaceTaskAuthorization(Base):
    __tablename__ = "workspace_task_authorizations"
    __table_args__ = {"schema": APP_SCHEMA}
    run_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.runs.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.users.id"))
    project_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.workspace_projects.id"), index=True)
    base_version_id: Mapped[str] = mapped_column(String(36))
    scope: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

class WorkspaceOperation(Base):
    __tablename__ = "workspace_operations"
    __table_args__ = {"schema": APP_SCHEMA}
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(32), default="completed")
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

class WorkspaceDraft(Base):
    __tablename__ = "workspace_drafts"
    __table_args__ = {"schema": APP_SCHEMA}
    project_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.workspace_projects.id", ondelete="CASCADE"), primary_key=True)
    revision: Mapped[int] = mapped_column(default=0)

class WorkspaceDraftRevision(Base):
    __tablename__ = "workspace_draft_revisions"
    __table_args__ = (UniqueConstraint("project_id", "revision", name="uq_workspace_draft_revision"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.workspace_projects.id", ondelete="CASCADE"), index=True)
    revision: Mapped[int] = mapped_column()
    base_version_id: Mapped[str] = mapped_column(String(36))
    files: Mapped[dict[str, Any]] = mapped_column(JSONB)
    assets: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    main_file: Mapped[str | None] = mapped_column(String(300), nullable=True)
    candidate_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    conflicts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

class WorkspaceImport(Base):
    __tablename__ = "workspace_imports"
    __table_args__ = {"schema": APP_SCHEMA}
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.workspace_projects.id", ondelete="CASCADE"), index=True)
    files: Mapped[dict[str, Any]] = mapped_column(JSONB)
    assets: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
