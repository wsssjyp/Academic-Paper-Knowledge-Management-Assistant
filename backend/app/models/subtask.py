"""Durable, parent-owned asynchronous agent tasks."""
from datetime import datetime
from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.models.orm import Base, APP_SCHEMA, utcnow


class AgentSubtask(Base):
    __tablename__ = "agent_subtasks"
    __table_args__ = (UniqueConstraint("parent_run_id", "tool_call_id", name="uq_subtask_dispatch"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    parent_run_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.runs.id", ondelete="CASCADE"), index=True)
    tool_call_id: Mapped[str] = mapped_column(String(200))
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    project_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    thread_id: Mapped[str] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(32), index=True, default="queued")
    checkpoint_ns: Mapped[str] = mapped_column(String(100))
    output_dir: Mapped[str] = mapped_column(String(250))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
