"""Rebuildable conversation projections; checkpoints and artifacts remain sources."""
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.orm import APP_SCHEMA, Base, new_id, utcnow


class ContextHistorySource(Base):
    __tablename__ = "context_history_sources"
    __table_args__ = (UniqueConstraint("thread_id", "message_id", "revision", name="uq_context_source_revision"),
        Index("ix_context_source_scope", "user_id", "thread_id", "status"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"))
    thread_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.threads.id", ondelete="CASCADE"))
    run_id: Mapped[str] = mapped_column(String(64))
    subtask_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    message_id: Mapped[str] = mapped_column(String(200))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    kind: Mapped[str] = mapped_column(String(24))
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="active")
    review_status: Mapped[str] = mapped_column(String(24), default="not_applicable")
    corrected_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    locator: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    source_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContextHistoryChunk(Base):
    __tablename__ = "context_history_chunks"
    __table_args__ = (UniqueConstraint("source_id", "start_offset", name="uq_context_chunk_offset"),
        Index("ix_context_chunk_scope", "user_id", "thread_id"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.context_history_sources.id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(String(64))
    thread_id: Mapped[str] = mapped_column(String(36))
    start_offset: Mapped[int] = mapped_column(Integer)
    end_offset: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    searchable: Mapped[str] = mapped_column(Text)


class ContextHistoryJob(Base):
    __tablename__ = "context_history_jobs"
    __table_args__ = (UniqueConstraint("source_id", "operation", name="uq_context_history_job"),
        Index("uq_context_history_scope_job", "thread_id", "operation", unique=True,
              postgresql_where=text("source_id IS NULL"), sqlite_where=text("source_id IS NULL")), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(64))
    thread_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.threads.id", ondelete="CASCADE"))
    source_id: Mapped[str | None] = mapped_column(ForeignKey(f"{APP_SCHEMA}.context_history_sources.id", ondelete="CASCADE"), nullable=True)
    operation: Mapped[str] = mapped_column(String(24), default="index")
    status: Mapped[str] = mapped_column(String(24), default="pending")
    cursor: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
