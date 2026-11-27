import hashlib

import pytest

from app.config import settings
from app.maintenance.verify_ingestion_files import verify_files
from app.models.paper import ParsedPaper, TagSet
from app.services.ingestion import IngestionService, ingestion_service


def test_index_artifacts_are_readable_from_a_fresh_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    original = tmp_path / "paper.pdf"
    original.write_bytes(b"original upload")
    digest = hashlib.sha256(original.read_bytes()).hexdigest()
    parsed = ParsedPaper(paper_id=digest, file_hash=digest, title="Paper", filename=original.name,
                         chunks=["saved chunk"], tags=TagSet())
    writer = IngestionService()
    for name in ("parsed", "prepared"):
        writer._write_snapshot(writer._snapshot("upload", name), parsed)

    assert verify_files("upload", digest, digest, original, "index") == {
        "original_pdf": "ok", "parsed": "ok", "prepared": "ok",
    }

    original.write_bytes(b"wrong version")
    assert verify_files("upload", digest, digest, original, "index")["original_pdf"] == "hash_mismatch"
    prepared = ingestion_service._snapshot("upload", "prepared")
    prepared.write_text("not a snapshot", encoding="utf-8")
    assert verify_files("upload", digest, digest, original, "index")["prepared"] == "invalid_snapshot"


@pytest.mark.parametrize(("stage", "parsed_result", "prepared_result"), [
    ("parse", "not_created", "not_created"),
    ("enrich", "missing", "not_created"),
    ("index", "missing", "missing"),
])
def test_empty_mount_detects_files_required_at_the_persisted_stage(
        tmp_path, monkeypatch, stage, parsed_result, prepared_result):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    assert verify_files("upload", "paper", "hash", tmp_path / "paper.pdf", stage) == {
        "original_pdf": "missing", "parsed": parsed_result, "prepared": prepared_result,
    }
