"""Upload boundary tests use explicit fakes; they never contact the application DB."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
import hashlib

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.config import settings
from app.models.paper import ParsedPaper
from app.services import ingestion
from app.services.parser_resources import resources, ParserLimits, ParserResourceError


@pytest.mark.asyncio
async def test_copy_is_bounded_and_schedules_parse(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    content = b"pdf-content" * 200_000
    class Source:
        offset = 0
        async def read(self, count):
            assert 0 < count <= 1024**2
            result = content[self.offset:self.offset + count]
            self.offset += len(result)
            return result
    digest = hashlib.sha256(content).hexdigest()
    async def inspect(operation, path, **kwargs):
        assert operation == "inspect" and path.stat().st_size == len(content)
        return ParsedPaper(paper_id=digest, dedup_key=digest, file_hash=digest,
                           title="Example", filename="source.pdf")
    from app.services import pdf_process
    monkeypatch.setattr(pdf_process, "run_pdf", inspect)
    papers = SimpleNamespace(find_by_dedup=AsyncMock(return_value=None),
        upsert_paper=AsyncMock(), create_upload=AsyncMock(), update_upload=AsyncMock())
    schedule = AsyncMock()
    monkeypatch.setattr(ingestion, "schedule", schedule)
    service = ingestion.IngestionService(papers=papers, vectors=object())
    paper, upload_id, path = await service.accept_upload(SimpleNamespace(add=lambda _: None),
        user_id="u", filename="input.pdf", upload_file=Source(), limits=ParserLimits())
    assert paper.paper_id == digest
    assert path == str(tmp_path / f"{upload_id}.pdf")
    assert schedule.call_args.args[1:] == ("paper_parse", upload_id)
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.asyncio
async def test_copy_over_limit_removes_part(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    source = SimpleNamespace(read=AsyncMock(return_value=b"12345"))
    with pytest.raises(ingestion.UploadTooLarge):
        await ingestion.IngestionService(papers=object(), vectors=object()).accept_upload(
            object(), user_id="u", filename="input.pdf", upload_file=source,
            limits=ParserLimits(upload_bytes=4))
    assert not list(tmp_path.glob("*.part"))


def request(body=b"", *, headers=None):
    calls = []
    async def receive():
        calls.append(True)
        return {"type": "http.request", "body": body, "more_body": False}
    return Request({"type": "http", "method": "POST", "path": "/upload",
                    "headers": headers or []}, receive), calls


@pytest.mark.asyncio
async def test_capacity_rejection_does_not_read_body(monkeypatch):
    from app.api.papers import upload_paper
    monkeypatch.setattr(resources, "admit", AsyncMock(side_effect=ParserResourceError("busy", 429, 5)))
    req, reads = request()
    with pytest.raises(HTTPException) as failure:
        await upload_paper(req, SimpleNamespace(commit=AsyncMock()), SimpleNamespace(id="u"))
    assert failure.value.status_code == 429
    assert failure.value.headers["Retry-After"] == "5"
    assert not reads


@pytest.mark.asyncio
async def test_request_body_limit_without_content_length(tmp_path, monkeypatch):
    from app.api.papers import upload_paper
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    monkeypatch.setattr(settings, "max_upload_bytes", 4)
    monkeypatch.setattr(resources, "admit", AsyncMock())
    release = AsyncMock()
    monkeypatch.setattr(resources, "release", release)
    @asynccontextmanager
    async def lease(*args):
        yield
    monkeypatch.setattr(resources, "upload_lease", lease)
    req, reads = request(b"x" * (1024**2 + 5), headers=[
        (b"content-type", b"multipart/form-data; boundary=example")])
    with pytest.raises(HTTPException) as failure:
        await upload_paper(req, SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock()), SimpleNamespace(id="u"))
    assert failure.value.status_code == 413
    release.assert_awaited_once()


@pytest.mark.asyncio
async def test_multipart_header_growth_is_bounded_before_concatenation(tmp_path):
    from starlette.datastructures import Headers
    from app.api.papers import _UploadMultipartParser
    async def body():
        yield b'--example\r\nContent-Disposition: form-data; name="file"; filename="'
        for _ in range(20):
            yield b'x' * 65536
    parser = _UploadMultipartParser(Headers({'content-type':'multipart/form-data; boundary=example'}),
        body(), max_files=1, max_fields=0, temp_root=tmp_path, limits=ParserLimits())
    from python_multipart.exceptions import MultipartParseError
    with pytest.raises((ingestion.UploadTooLarge, MultipartParseError), match='header'):
        await parser.parse()
    assert len(parser._current_partial_header_value) <= 1024**2
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['committed', 'rolled_back', 'unknown'])
async def test_lost_commit_response_preserves_committed_or_unknown_original(tmp_path, monkeypatch, outcome):
    from app.api import papers
    from sqlalchemy.exc import OperationalError
    monkeypatch.setattr(settings, 'upload_dir', str(tmp_path))
    failure = OperationalError('COMMIT', {}, RuntimeError('connection lost'))
    session = SimpleNamespace(commit=AsyncMock(side_effect=[None, failure]), rollback=AsyncMock())
    release = AsyncMock()
    monkeypatch.setattr(resources, 'admit', AsyncMock())
    monkeypatch.setattr(resources, 'mark_queued', AsyncMock())
    monkeypatch.setattr(resources, 'release', release)
    @asynccontextmanager
    async def lease(*args):
        yield
    @asynccontextmanager
    async def check():
        if outcome == 'unknown':
            raise failure
        yield SimpleNamespace(get=AsyncMock(return_value=object() if outcome == 'committed' else None))
    monkeypatch.setattr(resources, 'upload_lease', lease)
    monkeypatch.setattr(papers, 'session_scope', check)
    created = []
    async def accept(*args, upload_id, **kwargs):
        path = tmp_path/(upload_id+'.pdf')
        path.write_bytes(b'pdf')
        created.append(path)
        return ParsedPaper(paper_id='a'*64, file_hash='a'*64, title='T', filename='a.pdf'), upload_id, str(path)
    monkeypatch.setattr(papers, 'ingestion_service', SimpleNamespace(accept_upload=accept))
    body = (b'--example\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n\r\npdf\r\n--example--\r\n')
    req, _ = request(body, headers=[(b'content-type', b'multipart/form-data; boundary=example')])
    with pytest.raises(HTTPException) as caught:
        await papers.upload_paper(req, session, SimpleNamespace(id='u'))
    assert caught.value.status_code == 503
    assert created[0].exists() is (outcome != 'rolled_back')
    if outcome == 'committed':
        release.assert_not_awaited()
    elif outcome == 'unknown':
        assert release.await_args.kwargs == {'keep_evidence':True}
    else:
        release.assert_awaited_once()


@pytest.mark.asyncio
async def test_parse_handoff_commits_snapshot_and_continuation(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    depth = 0
    job = SimpleNamespace(stage="parse", status="running", attempts=1, error_code=None)
    @asynccontextmanager
    async def scope():
        nonlocal depth
        depth += 1
        try:
            yield SimpleNamespace(get=AsyncMock(return_value=job))
        finally:
            depth -= 1
    parsed = ParsedPaper(paper_id="a" * 64, file_hash="b" * 64, title="Title", filename="a.pdf")
    async def parse(path, **kwargs):
        assert depth == 0 and kwargs["upload_id"] == "up"
        return parsed
    async def schedule(session, kind, upload_id, **kwargs):
        assert depth == 1 and kind == "paper" and upload_id == "up"
        assert (tmp_path / "ingestion/up/parsed.json").exists()
        assert job.stage == "enrich" and job.status == "queued"
    monkeypatch.setattr(ingestion, "session_scope", scope)
    monkeypatch.setattr(ingestion, "parse_document", parse)
    dispatch = AsyncMock(side_effect=schedule)
    monkeypatch.setattr(ingestion, "schedule", dispatch)
    service = ingestion.IngestionService(papers=object(), vectors=object())
    await service._run_stages(parsed.paper_id, "up", tmp_path / "source.pdf", parsed.file_hash,
                              handoff=True, limits=ParserLimits())
    dispatch.assert_awaited_once()
    job.stage, job.status = "parse", "running"
    monkeypatch.setattr(ingestion, "parse_document", AsyncMock(side_effect=AssertionError("reparsed")))
    await service._run_stages(parsed.paper_id, "up", tmp_path / "source.pdf", parsed.file_hash,
                              handoff=True, limits=ParserLimits())
    assert dispatch.await_count == 2


@pytest.mark.asyncio
async def test_artifact_handoff_updates_usage_before_intermediate_deletion(tmp_path, monkeypatch):
    from app.services.parse_artifact import ParseArtifact
    monkeypatch.setattr(settings, 'upload_dir', str(tmp_path))
    source = tmp_path/'source.pdf'
    source.write_bytes(b'pdf')
    root = tmp_path/'parsed'/'id'
    root.mkdir(parents=True)
    (root/'manifest.json').write_bytes(b'{}')
    (root/'batch-0000.md').write_bytes(b'body')
    (root/'merged.md').write_bytes(b'body')
    intermediate = root/'batch-0000.pdf'
    intermediate.write_bytes(b'input' * 100)
    artifact = ParseArtifact(paper={'paper_id':'id', 'file_hash':'id', 'title':'T', 'filename':'f.pdf'},
        revision='r', manifest_ref=str(root/'manifest.json'), batch_refs=[str(root/'batch-0000.md')],
        merged_ref=str(root/'merged.md'), merged_sha256=hashlib.sha256(b'body').hexdigest(), markdown_bytes=4)
    job = SimpleNamespace(stage='parse', status='running', attempts=1, error_code=None)
    @asynccontextmanager
    async def scope():
        yield SimpleNamespace(get=AsyncMock(return_value=job))
    calls = []
    async def usage(upload_id, value):
        calls.append((value, intermediate.exists()))
    monkeypatch.setattr(ingestion, 'session_scope', scope)
    monkeypatch.setattr(ingestion, 'parse_document', AsyncMock(return_value=artifact))
    monkeypatch.setattr(ingestion, 'schedule', AsyncMock())
    monkeypatch.setattr(resources, 'set_usage', usage)
    await ingestion.IngestionService(papers=object(), vectors=object())._run_stages(
        'id', 'up', source, 'id', handoff=True, limits=ParserLimits())
    assert calls[0] == (0, True)
    assert calls[1][0] > 0 and calls[1][1] is False
    assert (root/'merged.md').read_bytes() == b'body'
    assert job.stage == 'enrich' and job.status == 'queued'




@pytest.mark.asyncio
async def test_only_paper_rabbit_queues_reject_overflow():
    from app.services.task_dispatch import Broker, PAPER, PAPER_PARSE, RUN
    channel = SimpleNamespace(declare_exchange=AsyncMock(), declare_queue=AsyncMock())
    for route in (PAPER, PAPER_PARSE, RUN):
        await Broker().topology(channel, route)
        args = channel.declare_queue.call_args.kwargs["arguments"]
        if route in (PAPER, PAPER_PARSE):
            assert args["x-max-length"] == 32
            assert args["x-max-length-bytes"] == 1024**2
            assert args["x-overflow"] == "reject-publish"
        else:
            assert "x-max-length" not in args


@pytest.mark.asyncio
async def test_document_capacity_wait_does_not_consume_attempt(tmp_path, monkeypatch):
    from app.models.orm import Upload, utcnow
    from app.models.task_dispatch import IngestionJob
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    job = SimpleNamespace(stage="parse", status="queued", attempts=0,
                          next_at=utcnow(), error_code=None)
    upload = SimpleNamespace(id="up", paper_id="a" * 64, user_id="u", file_path="source.pdf")
    intent = SimpleNamespace(target_id="up", routing_blocked=False, consumed_at=None)
    async def get(model, key):
        return upload if model is Upload else job if model is IngestionJob else None
    @asynccontextmanager
    async def scope():
        yield SimpleNamespace(get=get)
    monkeypatch.setattr(ingestion, "session_scope", scope)
    monkeypatch.setattr(ingestion, "consume_intent", AsyncMock(return_value=intent))
    monkeypatch.setattr(resources, "get_limits", AsyncMock(
        side_effect=ParserResourceError("parser_document_capacity_exhausted", 429, 7)))
    dispatch = AsyncMock()
    monkeypatch.setattr(ingestion, "schedule", dispatch)
    papers = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(status="queued", file_hash="b" * 64)),
                             update_upload=AsyncMock())
    service = ingestion.IngestionService(papers=papers, vectors=object())
    failure = AsyncMock()
    monkeypatch.setattr(service, "_finish_failure", failure)
    await service.handle_parse_dispatch("dispatch")
    assert job.status == "queued" and job.attempts == 0
    assert job.error_code == "parser_document_capacity_exhausted"
    assert dispatch.call_args.args[1:] == ("paper_parse", "up")
    assert dispatch.call_args.kwargs["when"] == job.next_at
    failure.assert_not_awaited()
