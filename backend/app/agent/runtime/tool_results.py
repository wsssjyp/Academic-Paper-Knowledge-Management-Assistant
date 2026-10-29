"""Durable authenticated references for tool outputs exceeding model budgets."""
import asyncio
import hashlib
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5
from sqlalchemy import select

from app.config import settings
from app.db import session_scope
from app.models.orm import Artifact, Run


async def persist_tool_result(*, run_id, thread_id, user_id, tool_call_id, content):
    identifier = str(uuid5(NAMESPACE_URL, f"tool-result:{run_id}:{tool_call_id}"))
    encoded = content.encode("utf-8")
    checksum = hashlib.sha256(encoded).hexdigest()
    # Bytes are deduplicated only inside the authenticated owner's namespace.
    # Call metadata and URLs remain distinct for every run/tool-call identity.
    owner = hashlib.sha256(user_id.encode()).hexdigest()
    path = settings.artifact_path / "tool-results" / owner / f"{checksum}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    async with session_scope() as session:
        run = await session.scalar(select(Run).where(Run.id == run_id).with_for_update())
        if run is None or run.user_id != user_id or run.thread_id != thread_id:
            raise PermissionError("Tool result run ownership mismatch")
        existing = await session.get(Artifact, identifier)
        if existing is None:
            if path.is_file():
                actual = await asyncio.to_thread(path.read_bytes)
                if hashlib.sha256(actual).hexdigest() != checksum:
                    raise ValueError("Stored tool result integrity conflict")
            else:
                temporary = path.with_suffix(f".{uuid4().hex}.tmp")
                try:
                    await asyncio.to_thread(temporary.write_bytes, encoded)
                    await asyncio.to_thread(temporary.replace, path)
                finally:
                    temporary.unlink(missing_ok=True)
            session.add(Artifact(id=identifier, run_id=run_id, thread_id=thread_id, user_id=user_id,
                path=str(path), kind="tool_result", mime_type="application/json",
                size_bytes=len(encoded), expires_at=None))
        elif existing.user_id != user_id or existing.run_id != run_id or existing.thread_id != thread_id:
            raise PermissionError("Tool result ownership mismatch")
        else:
            actual = await asyncio.to_thread(Path(existing.path).read_bytes)
            if hashlib.sha256(actual).hexdigest() != checksum:
                raise ValueError("Tool call returned conflicting content for its durable identity")
    return {"artifact_id": identifier, "sha256": checksum,
            "size_bytes": len(encoded), "url": f"/api/v2/artifacts/{identifier}?download=true"}
