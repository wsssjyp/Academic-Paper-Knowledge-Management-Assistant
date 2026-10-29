"""Initialize only the disposable stack, without calling external models."""
import asyncio
import subprocess
from importlib.metadata import version
from pathlib import Path

import httpx


async def main():
    import app
    if not Path(app.__file__).resolve().is_relative_to("/app/app"):
        raise RuntimeError("Acceptance must load the mounted source, not the base image's installed package")
    if version("mcp") != "1.27.0":
        raise RuntimeError("Acceptance base image needs the project's pinned MCP 1.27.0")
    subprocess.run(["python", "-m", "alembic", "upgrade", "head"], check=True)
    for attempt in range(30):
        try:
            async with httpx.AsyncClient(timeout=2) as client:
                response = await client.get("http://qdrant:6333/healthz")
                response.raise_for_status()
            break
        except httpx.HTTPError:
            if attempt == 29:
                raise
            await asyncio.sleep(1)
    from app.db import session_scope, close_db
    from app.services.vector_store import vector_store
    async with session_scope() as session:
        await vector_store.init_collection(session)
    await close_db()


asyncio.run(main())
