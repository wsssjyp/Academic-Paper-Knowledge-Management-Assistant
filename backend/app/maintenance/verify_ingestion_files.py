"""Read-only verification of the files an ingestion worker needs after restart."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path

from sqlalchemy import select

from app.config import settings
from app.db import session_scope
from app.models.orm import Paper, Upload
from app.models.task_dispatch import IngestionJob
from app.services.ingestion import ingestion_service

STAGES = ("parse", "enrich", "persist", "index")


def verify_files(upload_id, paper_id, file_hash, source, stage):
    """Use the worker's paths and snapshot loader, without taking ownership of the job."""
    root = settings.upload_path.resolve()
    required = {"parsed": stage != "parse", "prepared": stage in ("persist", "index")}

    def checked(path, inspect, *, mandatory=True):
        try:
            resolved = path.resolve()
            if not resolved.is_relative_to(root):
                return "outside_upload_volume"
            return inspect(resolved)
        except FileNotFoundError:
            return "missing" if mandatory else "not_created"
        except (OSError, RuntimeError):
            return "unreadable"
        except (ValueError, TypeError, KeyError):
            return "invalid_snapshot"

    def original(path):
        with path.open("rb") as handle:
            actual = hashlib.file_digest(handle, "sha256").hexdigest()
        return "ok" if actual == file_hash else "hash_mismatch"

    def snapshot(path, name):
        parsed = ingestion_service._read_snapshot(path, paper_id, file_hash)
        if name == "prepared" and (not parsed.chunks or parsed.tags is None):
            return "invalid_snapshot"
        return "ok"

    return {
        "original_pdf": checked(Path(source), original),
        **{
            name: checked(ingestion_service._snapshot(upload_id, name),
                          lambda path, name=name: snapshot(path, name), mandatory=mandatory)
            for name, mandatory in required.items()
        },
    }


async def verify_upload(upload_id, require_stage):
    async with session_scope() as session:
        record = (await session.execute(select(
            Upload.file_path, Paper.paper_id, Paper.file_hash, IngestionJob.stage, IngestionJob.status,
        ).select_from(Upload).join(Paper, Paper.paper_id == Upload.paper_id)
            .join(IngestionJob, IngestionJob.upload_id == Upload.id)
            .where(Upload.id == upload_id))).one_or_none()
    if record is None:
        return {"upload_id": upload_id, "ok": False, "error": "ingestion_job_not_found"}
    source, paper_id, file_hash, stage, status = record
    result = {"upload_id": upload_id, "stage": stage, "status": status, "ok": False}
    if stage not in STAGES or (require_stage is not None and stage != require_stage):
        return {**result, "error": "unexpected_stage"}
    checks = await asyncio.to_thread(verify_files, upload_id, paper_id, file_hash, source, stage)
    return {**result, "files": checks, "ok": all(value in ("ok", "not_created") for value in checks.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upload_id", help="ID returned by the PDF upload API")
    parser.add_argument("--require-stage", choices=STAGES)
    args = parser.parse_args()
    result = asyncio.run(verify_upload(args.upload_id, args.require_stage))
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
