"""Durable delivery state shared by Redis and AMQP."""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.orm import APP_SCHEMA, Base, utcnow


class TaskDispatch(Base):
    __tablename__ = "task_dispatches"
    __table_args__ = (
        Index("uq_task_dispatch_pending", "kind", "target_id", unique=True,
              postgresql_where=text("consumed_at IS NULL")),
        Index("ix_task_dispatch_due", "next_at"),
        {"schema": APP_SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    target_id: Mapped[str] = mapped_column(String(160))
    checkpoint_id: Mapped[str | None] = mapped_column(String(64))
    next_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    routing_blocked: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    diagnostic: Mapped[dict | None] = mapped_column(JSONB)
    failures: Mapped[int] = mapped_column(default=0)
    execution_attempts: Mapped[int] = mapped_column(default=0, server_default=text("0"))


class IngestionJob(Base):
    __tablename__ = "ingestion_jobs"
    __table_args__ = {"schema": APP_SCHEMA}

    upload_id: Mapped[str] = mapped_column(
        ForeignKey(f"{APP_SCHEMA}.uploads.id", ondelete="CASCADE"), primary_key=True)
    stage: Mapped[str] = mapped_column(String(16), default="parse")
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(default=0)
    next_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    error_code: Mapped[str | None] = mapped_column(String(64))
