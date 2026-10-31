"""Preview or apply a single-paper metadata correction with a mandatory backup.

python -m app.maintenance.repair_paper_metadata --paper-id ID
python -m app.maintenance.repair_paper_metadata --paper-id ID --apply --backup-file PATH
"""
import argparse
import asyncio
import json
from pathlib import Path

from qdrant_client import QdrantClient

from app.config import settings
from app.db import engine, session_factory
from app.services.paper_metadata import repair_paper_metadata


async def main(args) -> None:
    client = QdrantClient(url=settings.qdrant_url, api_key=settings.qdrant_api_key, check_compatibility=False)
    try:
        result = await repair_paper_metadata(session_factory, client, settings.qdrant_collection,
                                            settings.upload_path, args.paper_id, apply=args.apply,
                                            backup_path=args.backup_file)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        client.close()
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paper-id", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup-file", type=Path)
    args = parser.parse_args()
    if args.apply and args.backup_file is None:
        parser.error("--apply requires --backup-file (must not already exist)")
    asyncio.run(main(args))
