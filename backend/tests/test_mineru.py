"""Offline PDF preflight and resumable MinerU protocol tests."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from contextlib import asynccontextmanager

import fitz
import httpx
import pytest

from app.services import mineru


def pdf(path: Path, count=1):
    with fitz.open() as doc:
        for index in range(count):
            doc.new_page().insert_text((50, 50), f"Page {index + 1}")
        doc.set_metadata({"title": "Original title"})
        doc.save(path)
    return path


def config(monkeypatch, tmp_path, **kwargs):
    values = dict(upload_path=tmp_path, mineru_max_bytes=10_000_000, mineru_max_pages=20,
                  pdf_preprocess_strategy="split_only", mineru_poll_interval=0,
                  mineru_batch_timeout=900, mineru_base_url="https://mineru.net")
    values.update(kwargs)
    monkeypatch.setattr(mineru, "settings", SimpleNamespace(**values))
    original = mineru.parse_document
    from app.services.parser_resources import ParserLimits
    store = MemoryBatchStore()
    async def parse(path, **kwargs):
        return await original(path, resources=MemoryResources(), batch_store=store,
            limits=ParserLimits(batch_pdf_bytes=values['mineru_max_bytes'], batch_pdf_pages=values['mineru_max_pages'],
                poll_interval=values['mineru_poll_interval'], preprocess_strategy=values['pdf_preprocess_strategy']), **kwargs)
    monkeypatch.setattr(mineru, 'parse_document', parse)


def test_inspection_identity_has_no_body(tmp_path):
    path = pdf(tmp_path / "sample.pdf")
    result = mineru.inspect_pdf(path)
    assert result.paper_id == hashlib.sha256(path.read_bytes()).hexdigest()
    assert result.dedup_key == result.file_hash == result.paper_id
    assert result.title == "Original title"
    assert result.chunks == [] and result.full_text == ""


def test_contiguous_batches_and_reuse(monkeypatch, tmp_path):
    config(monkeypatch, tmp_path)
    path = pdf(tmp_path / "sample.pdf", 43)
    root = tmp_path / "batches"
    root.mkdir()
    state = {"strategy": "split_only"}
    manifest = root / "manifest.json"
    mineru.prepare_batches(path, root, state, manifest)
    assert [(b["start_page"], b["end_page"]) for b in state["batches"]] == [(1, 20), (21, 40), (41, 43)]
    assert all(not b["is_ocr"] for b in state["batches"])
    mineru.prepare_batches(path, root, state, manifest)
    (root / state["batches"][0]["filename"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="missing or changed"):
        mineru.prepare_batches(path, root, state, manifest)


def test_single_page_exceeds_limit(monkeypatch, tmp_path):
    config(monkeypatch, tmp_path, mineru_max_bytes=5)
    with pytest.raises(ValueError, match="page 1 exceeds"):
        mineru.prepare_batches(pdf(tmp_path / "large.pdf"), tmp_path, {"strategy": "split_only"}, tmp_path / "manifest.json")


def test_compression_missing_executable_falls_back_once(monkeypatch, tmp_path):
    path = pdf(tmp_path / "sample.pdf")
    config(monkeypatch, tmp_path, ghostscript_executable="missing-test-executable")
    state = {}
    manifest = tmp_path / "manifest.json"
    assert mineru._compress(path, tmp_path, state, manifest) == path
    assert state["compression"]["status"] == "failed"
    monkeypatch.setattr(mineru.subprocess, "run", lambda *a, **k: pytest.fail("compression must not repeat"))
    assert mineru._compress(path, tmp_path, state, manifest) == path


@pytest.mark.parametrize('outcome', ['accepted', 'rejected', 'timeout'])
def test_compression_validates_candidate_and_never_repeats(monkeypatch, tmp_path, outcome):
    path = tmp_path/'uncompressed.pdf'
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 40), 'Original text')
        content = page.get_contents()[0]
        doc.update_stream(content, doc.xref_stream(content) + b' ' * 100_000, compress=False)
        doc.save(path, deflate=False)
    config(monkeypatch, tmp_path)
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if '--version' in args:
            return SimpleNamespace(stdout='test-gs')
        assert kwargs['timeout'] == 120
        if outcome == 'timeout':
            raise mineru.subprocess.TimeoutExpired(args, 120)
        with fitz.open(path) as original:
            if outcome == 'accepted':
                original.save(tmp_path/'compressed.pdf', deflate=True, garbage=4)
            else:
                with fitz.open() as invalid:
                    invalid.new_page().insert_text((40, 40), 'Changed text')
                    invalid.save(tmp_path/'compressed.pdf')
        return SimpleNamespace()
    monkeypatch.setattr(mineru.subprocess, 'run', run)
    state, manifest = {}, tmp_path/'manifest.json'
    result = mineru._compress(path, tmp_path, state, manifest)
    assert result == (tmp_path/'compressed.pdf' if outcome == 'accepted' else path)
    assert state['compression']['status'] == ('failed' if outcome == 'timeout' else outcome)
    assert mineru._compress(path, tmp_path, state, manifest) == result
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_signature_upload_poll_artifact_and_resume(monkeypatch, tmp_path):
    config(monkeypatch, tmp_path)
    path = pdf(tmp_path / "sample.pdf")
    seen = []
    def handler(request):
        seen.append((request.method, request.url.path))
        if request.method == "POST":
            assert json.loads(request.content)["enable_table"] is True
            return httpx.Response(200, json={"code": 0, "data": {"task_id": "known", "file_url": "https://oss-mineru.openxlab.org.cn/input.pdf"}})
        if request.method == "PUT":
            return httpx.Response(200)
        if request.url.path.endswith("/known"):
            if not any(method == "PUT" for method, _ in seen):
                return httpx.Response(200, json={"code": 0, "data": {"state": "waiting-file"}})
            return httpx.Response(200, json={"code": 0, "data": {"state": "done", "markdown_url": "https://cdn-mineru.openxlab.org.cn/output.md"}})
        return httpx.Response(200, text="# Custom section\n\nOriginal content")
    original = httpx.AsyncClient
    monkeypatch.setattr(mineru.httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    result = await mineru.parse_document(path)
    assert "Original content" in result.load_paper(upload_root=tmp_path).full_text
    assert len(seen) == 5
    await mineru.parse_document(path)
    assert len(seen) == 5


def test_small_pdf_not_rewritten(monkeypatch, tmp_path):
    config(monkeypatch, tmp_path)
    path = pdf(tmp_path / "original.pdf")
    state = {"strategy": "split_only"}
    mineru.prepare_batches(path, tmp_path, state, tmp_path / "manifest.json")
    assert (tmp_path / "batch-0000.pdf").read_bytes() == path.read_bytes()


def test_batch_merge_only_identical_heading_at_boundary():
    merged = mineru._merge_markdown_batches(["# Method\n\nBody", "# Method\n\nContinuation", "# method\n\nDifferent"])
    assert merged.count("# Method") == 1
    assert "Continuation" in merged and "# method" in merged
    assert mineru._merge_markdown_batches(["# Method\n\nBody", "Prior text\n\n# Method\n"]).count("# Method") == 2


@pytest.mark.asyncio
async def test_retry_after_and_asset_repair(monkeypatch, tmp_path):
    config(monkeypatch, tmp_path)
    calls = []
    sleeps = []
    async def sleep(delay):
        sleeps.append(delay)
    monkeypatch.setattr(mineru.asyncio, "sleep", sleep)
    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "4"})
        return httpx.Response(200, content=b"image", headers={"Content-Type": "image/png"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        state = {}
        source = '![Figure](figure.png "title")'
        result = await mineru._assets(source, "https://cdn-mineru.openxlab.org.cn/full.md", tmp_path, "doc", client,
                                      mineru.time.time() + 100, state, tmp_path / "manifest.json")
        assert "/api/v2/papers/doc/assets/" in result
        assert "figure.png" not in result
        assert sleeps == [4]
        assert mineru._assets_intact(state, tmp_path)
        item = next(iter(state["assets"].values()))
        (tmp_path / "assets" / item["filename"]).write_bytes(b"corrupt")
        assert not mineru._assets_intact(state, tmp_path)
        await mineru._assets(source, "https://cdn-mineru.openxlab.org.cn/full.md", tmp_path, "doc", client,
                             mineru.time.time() + 100, state, tmp_path / "manifest.json")
        assert mineru._assets_intact(state, tmp_path)
        assert len(calls) == 3


@pytest.mark.asyncio
async def test_unknown_submission_is_never_reposted(monkeypatch, tmp_path):
    config(monkeypatch, tmp_path)
    path = pdf(tmp_path / "sample.pdf")
    calls = []
    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("unknown outcome", request=request)
    original = httpx.AsyncClient
    monkeypatch.setattr(mineru.httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    with pytest.raises(httpx.ReadTimeout) as failure:
        await mineru.parse_document(path)
    assert failure.value.keep_evidence is True
    assert failure.value.parser_error_code == 'mineru_submission_unknown'
    with pytest.raises(ValueError, match="outcome unknown"):
        await mineru.parse_document(path)
    assert len(calls) == 1


@pytest.mark.parametrize("url", ["http://mineru.net/a", "https://127.0.0.1/a", "https://evilmineru.net/a", "https://mineru.net:444/a", "https://other.oss-cn-shanghai.aliyuncs.com/a", "https://evil.mineru.oss-cn-shanghai.aliyuncs.com/a"])
def test_artifact_urls_reject_untrusted_destinations(url):
    with pytest.raises(ValueError):
        mineru._trusted_url(url)


def test_artifact_url_accepts_exact_mineru_oss_host():
    url = "https://mineru.oss-cn-shanghai.aliyuncs.com/input.pdf"
    assert mineru._trusted_url(url) == url


class MemoryResources:
    """Explicit offline injection, never a production fallback."""
    @asynccontextmanager
    async def capacity(self, *args):
        yield SimpleNamespace(token='test', retain=lambda: None)

    async def rate_limit(self, *args):
        return None


class MemoryBatchStore:
    def __init__(self):
        self.rows = {}

    async def load(self, batch):
        return self.rows.get(batch['ordinal'], batch)

    async def save(self, batch, token=None):
        self.rows[batch['ordinal']] = dict(batch)
