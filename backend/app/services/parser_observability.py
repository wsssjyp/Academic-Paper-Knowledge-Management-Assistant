"""Small durable parser gauges for worker logs; no content or storage paths."""
from __future__ import annotations

import json
import logging

from sqlalchemy import func, select

from app.db import session_scope
from app.models.orm import utcnow
from app.models.parsing import ParseAdmission, ParseBatch, ParseLease
from app.models.task_dispatch import IngestionJob

logger = logging.getLogger(__name__)


async def emit_snapshot() -> dict[str, int]:
    """Read deployment gauges in one short transaction, log after releasing it."""
    async with session_scope() as session:
        admissions = (await session.execute(select(ParseAdmission.status,
            func.count(), func.sum(ParseAdmission.reserved_bytes), func.sum(ParseAdmission.used_bytes))
            .where(ParseAdmission.status != "released").group_by(ParseAdmission.status))).all()
        leases = (await session.execute(select(ParseLease.kind, func.count())
            .where((ParseLease.expires_at > utcnow()) | ParseLease.retained.is_(True))
            .group_by(ParseLease.kind))).all()
        batches = (await session.execute(select(ParseBatch.state, func.count())
            .join(ParseAdmission, ParseAdmission.upload_id == ParseBatch.upload_id)
            .where(ParseAdmission.status != "released").group_by(ParseBatch.state))).all()
        jobs = (await session.execute(select(IngestionJob.error_code, func.count())
            .where(IngestionJob.error_code.is_not(None)).group_by(IngestionJob.error_code))).all()
    values = {
        "unfinished_documents": sum(count for _, count, _, _ in admissions),
        "workspace_reserved_bytes": sum(reserved or 0 for _, _, reserved, _ in admissions),
        "workspace_used_bytes": sum(used or 0 for _, _, _, used in admissions),
        "held_documents": sum(count for status, count, _, _ in admissions if status == "held"),
        "unknown_submissions": sum(count for state, count in batches if state == "submission_unknown"),
        "documents_waiting_capacity": sum(count for code, count in jobs if code and "capacity" in code),
    }
    values.update({"active_" + kind: count for kind, count in leases})
    logger.info("parser_capacity_snapshot %s", json.dumps(values, sort_keys=True))
    return values
