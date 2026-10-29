"""Phase 26 authority, immutable provenance, suppression and transactional outboxes."""
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.orm import APP_SCHEMA, Base, new_id, utcnow


class StructuredMemoryEntry(Base):
    __tablename__ = "structured_memory_entries"
    __table_args__ = (Index("ix_structured_memory_owner_scope", "user_id", "project_id", "status"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"))
    project_id: Mapped[str | None] = mapped_column(ForeignKey(f"{APP_SCHEMA}.workspace_projects.id", ondelete="CASCADE"), nullable=True)
    scope: Mapped[str] = mapped_column(String(16), default="project")
    kind: Mapped[str] = mapped_column(String(32))
    content: Mapped[str] = mapped_column(Text)
    fact_key: Mapped[str] = mapped_column(String(200), default="", index=True)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(24), default="pending")
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    source_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    supersedes_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    superseded_by_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    evidence_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class StructuredMemoryEvidence(Base):
    __tablename__ = "structured_memory_evidence"
    __table_args__ = (UniqueConstraint("user_id", "scope_key", "kind", "source_id", "content_hash", "excerpt_hash", name="uq_structured_memory_evidence"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"))
    project_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    scope_key: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(32))
    source_id: Mapped[str] = mapped_column(String(200))
    content_hash: Mapped[str] = mapped_column(String(64))
    excerpt_hash: Mapped[str] = mapped_column(String(64))
    excerpt: Mapped[str] = mapped_column(Text)
    locator: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    source_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class StructuredMemoryRevision(Base):
    __tablename__ = "structured_memory_revisions"
    __table_args__ = (UniqueConstraint("entry_id", "revision", name="uq_structured_memory_revision"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    entry_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.structured_memory_entries.id", ondelete="CASCADE"), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MemorySuppression(Base):
    __tablename__ = "memory_suppressions"
    __table_args__ = (UniqueConstraint("user_id", "scope_key", "key", name="uq_memory_suppression"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"))
    scope_key: Mapped[str] = mapped_column(String(64))
    key: Mapped[str] = mapped_column(String(300))
    entry_id: Mapped[str] = mapped_column(String(36))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MemoryMutation(Base):
    __tablename__ = "memory_mutations"
    __table_args__ = (UniqueConstraint("user_id", "idempotency_key", name="uq_memory_mutation"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"))
    idempotency_key: Mapped[str] = mapped_column(String(160))
    request_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MemoryProjectMode(Base):
    __tablename__ = "memory_project_modes"
    __table_args__ = {"schema": APP_SCHEMA}
    project_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.workspace_projects.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"))
    mode: Mapped[str] = mapped_column(String(16), default="off")
    experiment_group: Mapped[str | None] = mapped_column(String(64), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MemoryIndexJob(Base):
    __tablename__ = "memory_index_jobs"
    __table_args__ = (UniqueConstraint("entry_id", "revision", "operation", name="uq_memory_index_job"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    project_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    entry_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.structured_memory_entries.id", ondelete="CASCADE"))
    revision: Mapped[int] = mapped_column(Integer)
    operation: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MemorySourceJob(Base):
    __tablename__ = "memory_source_jobs"
    __table_args__ = (UniqueConstraint("user_id", "source_event_id", name="uq_memory_source_job"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    source_event_id: Mapped[str] = mapped_column(String(200))
    source_data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
