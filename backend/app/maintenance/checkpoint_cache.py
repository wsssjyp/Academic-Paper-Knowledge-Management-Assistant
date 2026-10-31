"""Explicit installation: python -m app.maintenance.checkpoint_cache install.

Uses the application's exact native Saver connection/schema routing. Does not
alter application tables, move checkpoints, flush Redis or remove any history.
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app.agent.checkpoint_cache.versions import PostgresCheckpointVersions
from app.db import LANGGRAPH_DSN


async def install():
    async with AsyncPostgresSaver.from_conn_string(LANGGRAPH_DSN) as saver:
        await saver.setup()
    versions = await PostgresCheckpointVersions.connect(LANGGRAPH_DSN)
    try:
        await versions.install()
        if not await versions.ready():
            raise RuntimeError("Checkpoint cache installation validation failed")
        print(f"Checkpoint cache format 1 installed in schema {versions.schema}; cache remains opt-in.")
    finally:
        await versions.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install"])
    parser.parse_args()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(install())


if __name__ == "__main__":
    main()
