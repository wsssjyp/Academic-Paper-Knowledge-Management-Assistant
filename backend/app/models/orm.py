"""SQLAlchemy models for the Postgres application schema."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.config import settings
from app.agent.state.definitions import GRAPH_VERSION

APP_SCHEMA = settings.postgres_schema


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return str(uuid4())


class Base(DeclarativeBase):
    """Declarative base for all application tables."""

    pass


class GraphRelease(Base):
    __tablename__ = "graph_release"
    __table_args__ = {"schema": APP_SCHEMA}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    active_generation: Mapped[str] = mapped_column(String(32))
    previous_generation: Mapped[str | None] = mapped_column(String(32))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    change_sequence: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    verified_generation: Mapped[str | None] = mapped_column(String(32))
    verified_sequence: Mapped[int | None] = mapped_column(BigInteger)


class User(Base):
    __tablename__ = "users"
    __table_args__ = {"schema": APP_SCHEMA}

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str | None] = mapped_column(
        String(64),
        unique=True,
        index=True,
        nullable=True,
    )
    password_hash: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )
    display_name: Mapped[str] = mapped_column(String(200), default="Default User")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = {"schema": APP_SCHEMA}

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"),
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class Thread(Base):
    __tablename__ = "threads"
    __table_args__ = {"schema": APP_SCHEMA}

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"),
        index=True,
    )
    title: Mapped[str] = mapped_column(String(300), default="Untitled thread")
    project_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey(f"{APP_SCHEMA}.workspace_projects.id", ondelete="RESTRICT"),
        nullable=True, index=True,
    )
    graph_version: Mapped[str] = mapped_column(String(40), default=GRAPH_VERSION, nullable=False)
    active_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_run_sequence: Mapped[int] = mapped_column(BigInteger, default=1, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        default=dict,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = {"schema": APP_SCHEMA}

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    thread_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey(f"{APP_SCHEMA}.threads.id", ondelete="CASCADE"),
        index=True,
    )
    role: Mapped[str] = mapped_column(String(32))
    content: Mapped[str] = mapped_column(Text)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        default=dict,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (
        UniqueConstraint("thread_id", "idempotency_key", name="uq_runs_thread_idempotency"),
        UniqueConstraint("thread_id", "queue_sequence", name="uq_runs_thread_queue_sequence"),
        {"schema": APP_SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    thread_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey(f"{APP_SCHEMA}.threads.id", ondelete="CASCADE"),
        index=True,
    )
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"),
        index=True,
    )
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    lifecycle_revision: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    queue_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    user_message_id: Mapped[str | None] = mapped_column(String(36).evaluates_none(), default=new_id, nullable=True)
    checkpoint_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    mode: Mapped[str] = mapped_column(String(32), default="normal")
    kind: Mapped[str] = mapped_column(String(16), default="async", index=True)
    delivery_status: Mapped[str] = mapped_column(
        String(32),
        default="pending",
        index=True,
    )
    artifact_id: Mapped[str | None] = mapped_column(
        String(36),
        nullable=True,
        index=True,
    )
    parent_run_id: Mapped[str | None] = mapped_column(
        String(36),
        nullable=True,
        index=True,
    )
    input_json: Mapped[dict[str, Any]] = mapped_column(
        "input",
        JSONB,
        default=dict,
        nullable=False,
    )
    output_json: Mapped[dict[str, Any] | None] = mapped_column(
        "output",
        JSONB,
        nullable=True,
    )
    state_json: Mapped[dict[str, Any]] = mapped_column(
        "state",
        JSONB,
        default=dict,
        nullable=False,
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )
    done_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class ToolOperation(Base):
    __tablename__ = "tool_operations"
    __table_args__ = {"schema": APP_SCHEMA}
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.runs.id", ondelete="CASCADE"), index=True)
    execution_id: Mapped[str] = mapped_column(String(200))
    call_id: Mapped[str] = mapped_column(String(200))
    user_id: Mapped[str] = mapped_column(String(64))
    tool_name: Mapped[str] = mapped_column(String(128))
    contract_version: Mapped[str] = mapped_column(String(32), default="1")
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB)
    arguments_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), default="pending")
    attempt_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    business_result_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ToolApproval(Base):
    __tablename__ = "tool_approvals"
    __table_args__ = {"schema": APP_SCHEMA}
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    operation_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.tool_operations.id", ondelete="CASCADE"), unique=True)
    arguments_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), default="pending")
    approver_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Artifact(Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        Index("ix_artifacts_thread_created", "thread_id", "created_at"),
        Index("ix_artifacts_expires", "expires_at"),
        {"schema": APP_SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    thread_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey(f"{APP_SCHEMA}.threads.id", ondelete="CASCADE"),
        index=True,
    )
    run_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey(f"{APP_SCHEMA}.runs.id", ondelete="CASCADE"),
        index=True,
    )
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"),
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(40), default="report")
    path: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str] = mapped_column(String(160), default="application/json")
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("run_id", "seq", name="uq_events_run_seq"),
        Index("ix_events_run_created", "run_id", "created_at"),
        {"schema": APP_SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey(f"{APP_SCHEMA}.runs.id", ondelete="CASCADE"),
        index=True,
    )
    seq: Mapped[int] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(String(80))
    event_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    parent_id: Mapped[str | None] = mapped_column(String(220), nullable=True)
    status: Mapped[str | None] = mapped_column(String(40), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class Paper(Base):
    __tablename__ = "papers"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_papers_dedup_key"),
        {"schema": APP_SCHEMA},
    )

    paper_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    title: Mapped[str] = mapped_column(Text)
    authors: Mapped[list[str]] = mapped_column(JSONB, default=list)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    abstract: Mapped[str] = mapped_column(Text, default="")
    arxiv_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    filename: Mapped[str] = mapped_column(String(300))
    dedup_key: Mapped[str] = mapped_column(String(160))
    file_hash: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_keywords: Mapped[list[str]] = mapped_column(JSONB, default=list)
    directions: Mapped[list[str]] = mapped_column(JSONB, default=list)
    proposed_methods: Mapped[list[str]] = mapped_column(JSONB, default=list)
    compared_methods: Mapped[list[str]] = mapped_column(JSONB, default=list)
    innovations: Mapped[list[str]] = mapped_column(JSONB, default=list)
    datasets: Mapped[list[str]] = mapped_column(JSONB, default=list)
    result_summaries: Mapped[list[str]] = mapped_column(JSONB, default=list)
    experiments: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    research_relations: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    method_improvements: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        default=list,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )


class PaperChunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        UniqueConstraint("paper_id", "chunk_index", name="uq_chunks_paper_index"),
        Index("ix_chunks_paper_created", "paper_id", "created_at"),
        {"schema": APP_SCHEMA},
    )

    chunk_id: Mapped[str] = mapped_column(String(220), primary_key=True)
    paper_id: Mapped[str] = mapped_column(
        String(160),
        ForeignKey(f"{APP_SCHEMA}.papers.paper_id", ondelete="CASCADE"),
        index=True,
    )
    chunk_index: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section: Mapped[str] = mapped_column(String(300), default="")
    previous_chunk_id: Mapped[str | None] = mapped_column(
        String(220),
        nullable=True,
    )
    next_chunk_id: Mapped[str | None] = mapped_column(
        String(220),
        nullable=True,
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        default=dict,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class Direction(Base):
    __tablename__ = "directions"
    __table_args__ = {"schema": APP_SCHEMA}

    name: Mapped[str] = mapped_column(String(200), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class Method(Base):
    __tablename__ = "methods"
    __table_args__ = {"schema": APP_SCHEMA}

    name: Mapped[str] = mapped_column(String(200), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class PaperRelation(Base):
    __tablename__ = "paper_relations"
    __table_args__ = (
        UniqueConstraint(
            "relation_type",
            "source_type",
            "source_id",
            "target_type",
            "target_id",
            name="uq_paper_relations_edge",
        ),
        Index("ix_paper_relations_source", "source_type", "source_id"),
        Index("ix_paper_relations_target", "target_type", "target_id"),
        {"schema": APP_SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    relation_type: Mapped[str] = mapped_column(String(40))
    source_type: Mapped[str] = mapped_column(String(40))
    source_id: Mapped[str] = mapped_column(String(200))
    target_type: Mapped[str] = mapped_column(String(40))
    target_id: Mapped[str] = mapped_column(String(200))
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        default=dict,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )


class Upload(Base):
    __tablename__ = "uploads"
    __table_args__ = {"schema": APP_SCHEMA}

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"),
        index=True,
    )
    paper_id: Mapped[str | None] = mapped_column(
        String(160),
        ForeignKey(f"{APP_SCHEMA}.papers.paper_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    filename: Mapped[str] = mapped_column(String(300))
    file_path: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )


class Bm25State(Base):
    __tablename__ = "bm25_state"
    __table_args__ = {"schema": APP_SCHEMA}

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )

# Register phase-19 models after the common declarative base is defined.
from app.models import workspace, workspace_skills  # noqa: E402,F401


# Register phase 20 journals with shared metadata.
from app.models import memory_updates as _memory_updates  # noqa: E402,F401
from app.models import sandbox as _sandbox, subtask as _subtask  # noqa: E402,F401
from app.models import structured_memory as _structured_memory  # noqa: E402,F401
from app.models import context_history as _context_history  # noqa: E402,F401


class RunBudgetCall(Base):
    """One durable reservation per root task/provider invocation."""
    __tablename__ = "run_budget_calls"
    __table_args__ = ({"schema": APP_SCHEMA},)
    id: Mapped[str] = mapped_column(String(200), primary_key=True)
    root_run_id: Mapped[str] = mapped_column(String(36), ForeignKey(f"{APP_SCHEMA}.runs.id", ondelete="CASCADE"), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


# Include durable parsing tables in schema creation and Alembic metadata.
from app.models import parsing as _parsing  # noqa: E402,F401
