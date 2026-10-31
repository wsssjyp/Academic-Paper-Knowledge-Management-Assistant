"""Migrate only the disposable database and initialize its real vector index."""
import asyncio
import subprocess


async def main():
    subprocess.run(["python", "-m", "alembic", "upgrade", "head"], check=True)
    from app.db import session_scope, close_db
    from app.services.vector_store import vector_store
    async with session_scope() as session:
        await vector_store.init_collection(session)
    from app.agent.memory.index import memory_index
    await memory_index.initialize()
    await close_db()
    print("Isolated migrations and paper vector collection ready", flush=True)


asyncio.run(main())
