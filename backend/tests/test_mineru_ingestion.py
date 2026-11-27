"""Offline contract tests for the asynchronous paper library entrance."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fitz
import pytest

from app.config import settings
from app.models.paper import ParsedPaper, TagSet
from app.services import ingestion


@pytest.mark.asyncio
async def test_upload_only_inspects_original_and_binds_upload(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    with fitz.open() as doc:
        doc.new_page().insert_text((72, 72), "Original text")
        content = doc.tobytes()
    from app.services import pdf_process
    monkeypatch.setattr(pdf_process, "run_pdf", AsyncMock(
        side_effect=lambda operation, path, **kwargs: ingestion.inspect_pdf(path)))
    papers = SimpleNamespace(find_by_dedup=AsyncMock(return_value=None),
        upsert_paper=AsyncMock(), create_upload=AsyncMock(), update_upload=AsyncMock())
    service = ingestion.IngestionService(papers=papers, vectors=SimpleNamespace())
    monkeypatch.setattr(ingestion, "schedule", AsyncMock())
    paper, upload_id, path = await service.accept_upload(
        SimpleNamespace(add=lambda job: None), user_id="u", filename="sample.pdf", content=content)
    import hashlib
    assert paper.paper_id == hashlib.sha256(content).hexdigest()
    assert not paper.chunks and not paper.full_text
    assert open(path, "rb").read() == content
    assert papers.update_upload.call_args.kwargs["paper_id"] == paper.paper_id


@pytest.mark.asyncio
async def test_external_processing_runs_without_database_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    depth = 0
    job = SimpleNamespace(stage="parse", status="running")
    @asynccontextmanager
    async def scope():
        nonlocal depth
        depth += 1
        try:
            yield SimpleNamespace(get=AsyncMock(return_value=job), execute=AsyncMock())
        finally:
            depth -= 1
    parsed = ParsedPaper(paper_id="a" * 64, title="Title", filename="a.pdf",
        chunks=["original paragraph"], chunk_metadata=[{"chunk_id": "rev:c1"}])
    async def parse(path):
        assert depth == 0
        return parsed
    async def enrich(paper):
        assert depth == 0
        return paper
    def tags(paper):
        assert depth == 0
        assert paper.chunks == ["original paragraph"]
        return TagSet()
    row = SimpleNamespace(status="queued", error=None)
    papers = SimpleNamespace(get=AsyncMock(return_value=row), update_upload=AsyncMock(),
        upsert_paper=AsyncMock(return_value=row), replace_relations=AsyncMock(),
        replace_chunks=AsyncMock(), mark_failed=AsyncMock())
    vectors = SimpleNamespace(index_paper=AsyncMock())
    monkeypatch.setattr(ingestion, "session_scope", scope)
    monkeypatch.setattr(ingestion, "parse_document", parse)
    monkeypatch.setattr(ingestion, "enrich_paper", enrich)
    monkeypatch.setattr(ingestion, "extract_tags", tags)
    service = ingestion.IngestionService(papers=papers, vectors=vectors)
    vectors.index_paper.side_effect = [TimeoutError(), None]
    with pytest.raises(TimeoutError):
        await service._run_stages(parsed.paper_id, "up", tmp_path / "file.pdf", parsed.file_hash)
    assert job.stage == "index"
    monkeypatch.setattr(ingestion, "parse_document", AsyncMock(side_effect=AssertionError("reparsed")))
    await service._run_stages(parsed.paper_id, "up", tmp_path / "file.pdf", parsed.file_hash)
    papers.replace_relations.assert_awaited_once()
    assert vectors.index_paper.await_count == 2
    assert row.status == "ready"
    papers.mark_failed.assert_not_called()


@pytest.mark.asyncio
async def test_deleted_source_delivery_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    @asynccontextmanager
    async def scope():
        yield object()
    parse = AsyncMock()
    monkeypatch.setattr(ingestion, "session_scope", scope)
    monkeypatch.setattr(ingestion, "parse_document", parse)
    papers = SimpleNamespace(get=AsyncMock(return_value=None))
    monkeypatch.setattr(ingestion, "consume_intent", AsyncMock(return_value=None))
    await ingestion.IngestionService(papers=papers, vectors=object()).handle_dispatch("missing")
    parse.assert_not_called()


@pytest.mark.asyncio
async def test_asset_access_requires_existing_paper_and_safe_local_path(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from app.api import papers as api
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    paper_id, asset_id = "a" * 64, "b" * 64 + ".png"
    directory = tmp_path / "parsed" / paper_id / "assets"
    directory.mkdir(parents=True)
    (directory / asset_id).write_bytes(b"local-raster")
    monkeypatch.setattr(api.paper_repository, "get", AsyncMock(return_value=object()))
    response = await api.get_paper_asset(paper_id, asset_id, object(), object())
    assert response.path == directory / asset_id
    assert response.headers["x-content-type-options"] == "nosniff"
    with pytest.raises(HTTPException) as error:
        await api.get_paper_asset(paper_id, "../manifest.json", object(), object())
    assert error.value.status_code == 404
    monkeypatch.setattr(api.paper_repository, "get", AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as error:
        await api.get_paper_asset(paper_id, asset_id, object(), object())
    assert error.value.status_code == 404


@pytest.mark.asyncio
async def test_same_document_claim_serializes_concurrent_deliveries(tmp_path, monkeypatch):
    import asyncio
    from app.services.ingestion_claim import paper_claim
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    order = []
    async def first():
        async with paper_claim("a" * 64):
            order.append("first-enter")
            await asyncio.sleep(.05)
            order.append("first-exit")
    async def second():
        await asyncio.sleep(.01)
        async with paper_claim("a" * 64):
            order.append("second-enter")
    await asyncio.gather(first(), second())
    assert order == ["first-enter", "first-exit", "second-enter"]
