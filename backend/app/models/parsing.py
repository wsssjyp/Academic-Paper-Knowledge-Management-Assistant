"""Durable parser admission, execution leases and per-batch recovery facts."""
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.orm import APP_SCHEMA, Base, utcnow


class ParseAdmission(Base):
    __tablename__ = "parse_admissions"
    __table_args__ = (Index("ix_parse_admissions_status", "status"), {"schema": APP_SCHEMA})
    upload_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(24), default="uploading")
    limits: Mapped[dict] = mapped_column(JSONB)
    reserved_bytes: Mapped[int] = mapped_column(BigInteger)
    used_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ParseLease(Base):
    __tablename__ = "parse_leases"
    __table_args__ = (Index("ix_parse_leases_kind", "kind"), {"schema": APP_SCHEMA})
    token: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    owner: Mapped[str] = mapped_column(String(200))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    retained: Mapped[bool] = mapped_column(default=False)


class ParseBatch(Base):
    __tablename__ = "parse_batches"
    __table_args__ = (UniqueConstraint("upload_id", "revision", "ordinal", name="uq_parse_batch_identity"),
                     Index("ix_parse_batches_upload", "upload_id"), {"schema": APP_SCHEMA})
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    upload_id: Mapped[str] = mapped_column(ForeignKey(f"{APP_SCHEMA}.uploads.id", ondelete="CASCADE"))
    revision: Mapped[str] = mapped_column(String(64))
    ordinal: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(32), default="prepared")
    task_id: Mapped[str | None] = mapped_column(String(200))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=0)
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[str | None] = mapped_column(String(36))
    bytes_written: Mapped[int] = mapped_column(BigInteger, default=0)
