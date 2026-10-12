"""Durable authenticated references for tool outputs exceeding model budgets."""
import asyncio
import hashlib
from uuid import NAMESPACE_URL, uuid5

from app.config import settings
from app.db import session_scope
from app.models.orm import Artifact


async def persist_tool_result(*, run_id, thread_id, user_id, tool_call_id, content):
    identifier = str(uuid5(NAMESPACE_URL, f"tool-result:{run_id}:{tool_call_id}"))
    path = settings.artifact_path / f"{identifier}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = content.encode("utf-8")
    async with session_scope() as session:
        existing = await session.get(Artifact, identifier)
        if existing is None:
            temporary = path.with_suffix(".tmp")
            await asyncio.to_thread(temporary.write_bytes, encoded)
            await asyncio.to_thread(temporary.replace, path)
            session.add(Artifact(id=identifier, run_id=run_id, thread_id=thread_id, user_id=user_id,
                path=str(path), kind="tool_result", mime_type="application/json",
                size_bytes=len(encoded), expires_at=None))
        elif existing.user_id != user_id or existing.run_id != run_id:
            raise PermissionError("Tool result ownership mismatch")
    return {"artifact_id": identifier, "sha256": hashlib.sha256(encoded).hexdigest(),
            "size_bytes": len(encoded), "url": f"/api/v2/artifacts/{identifier}/download"}
