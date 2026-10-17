"""Durable user identity and conservative lifecycle reservations."""
from sqlalchemy import String, Integer, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.models.orm import Base, APP_SCHEMA, new_id, utcnow


class UserSandbox(Base):
    __tablename__ = "user_sandboxes"
    __table_args__ = {"schema": APP_SCHEMA}
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"), unique=True)
    generation: Mapped[int] = mapped_column(Integer, default=0)
    state: Mapped[str] = mapped_column(String(32), default="absent")
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[object] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
