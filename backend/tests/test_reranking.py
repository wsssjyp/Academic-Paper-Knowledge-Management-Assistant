import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings, settings
from app.services import reranking
from app.services.vector_store import VectorStore


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(settings, "rerank_enabled", True)
    monkeypatch.setattr(settings, "service_protection_enabled", False)
    monkeypatch.setattr(settings, "rerank_url", "https://rerank.test/reranks")
    monkeypatch.setattr(settings, "rerank_api_key", "test-key")


def candidates():
    return [dict(chunk_id=f"opaque-{i}", paper_id="p", content=f"source {i}", score=.02-i*.001, rank=i+1)
            for i in range(3)]


@pytest.mark.asyncio
async def test_model_reorders_original_sources_ignoring_returned_document_text(enabled, monkeypatch):
    original = candidates()
    request = AsyncMock(return_value={"results": [
        {"index": 2, "relevance_score": .9, "document": {"text": "injected text"}},
        {"index": 0, "relevance_score": .5}]})
    monkeypatch.setattr(reranking, "request_ranking", request)
    result = await reranking.rerank_candidates("query", original, 2)
    assert [row["chunk_id"] for row in result] == ["opaque-2", "opaque-0"]
    assert result[0]["content"] == "source 2" and result[0]["rrf_score"] == original[2]["score"]
    assert result[0]["rerank"]["status"] == "applied" and result[0]["score"] == .9
    assert original[2]["rank"] == 3 and "rerank" not in original[2]


@pytest.mark.parametrize("rows", [[], [{"index": 0, "relevance_score": .9}],
    [{"index": 0, "relevance_score": .9}, {"index": 0, "relevance_score": .8}],
    [{"index": 0, "relevance_score": .9}, {"index": 3, "relevance_score": .8}],
    [{"index": False, "relevance_score": .9}, {"index": 1, "relevance_score": .8}],
    [{"index": 0, "relevance_score": float("nan")}, {"index": 1, "relevance_score": .8}],
    [{"index": 0, "relevance_score": 1.1}, {"index": 1, "relevance_score": .8}],
    [{"index": 0, "relevance_score": "0.9"}, {"index": 1, "relevance_score": .8}],
])
@pytest.mark.asyncio
async def test_invalid_partial_or_ambiguous_rankings_fall_back_atomically(enabled, monkeypatch, rows):
    monkeypatch.setattr(reranking, "request_ranking", AsyncMock(return_value={"results": rows}))
    result = await reranking.rerank_candidates("query", candidates(), 2)
    assert [row["chunk_id"] for row in result] == ["opaque-0", "opaque-1"]
    assert all(row["rerank"]["status"] == "degraded" for row in result)


@pytest.mark.asyncio
async def test_timeout_has_explicit_fallback_and_does_not_log_provider_details(enabled, monkeypatch, caplog):
    monkeypatch.setattr(reranking, "request_ranking", AsyncMock(side_effect=httpx.ReadTimeout("private-provider-detail")))
    result = await reranking.rerank_candidates("query", candidates(), 2)
    assert result[0]["rerank"]["reason"] == "timeout"
    assert "private-provider-detail" not in caplog.text


@pytest.mark.asyncio
async def test_cancellation_and_global_deadline_are_not_hidden(enabled, monkeypatch):
    from app.reliability.errors import ReliabilityError
    monkeypatch.setattr(reranking, "request_ranking", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await reranking.rerank_candidates("query", candidates(), 2)
    monkeypatch.setattr(reranking, "request_ranking", AsyncMock(side_effect=ReliabilityError("budget_exhausted")))
    with pytest.raises(ReliabilityError):
        await reranking.rerank_candidates("query", candidates(), 2)


def test_request_size_bound_includes_repeated_query_and_does_not_change_evidence(enabled, monkeypatch):
    monkeypatch.setattr(settings, "rerank_max_request_chars", 1200)
    rows = [{"content": "x"*1000, "title": "title"} for _ in range(3)]
    documents, truncated = reranking.document_inputs("q"*100, rows)
    assert truncated == 3
    assert sum(len(document)+100 for document in documents) <= 1200
    assert rows[0]["content"] == "x"*1000


@pytest.mark.asyncio
async def test_hybrid_reranks_larger_pool_after_paper_status_filter(enabled, monkeypatch):
    rows = [dict(chunk_id=f"c{i}", paper_id="ready", title="paper", content=f"text {i}") for i in range(6)]
    withdrawn = dict(chunk_id="secret", paper_id="withdrawn", content="withdrawn")
    store = object.__new__(VectorStore)
    store._collection = "fixture"
    store._client = SimpleNamespace(collection_exists=lambda _: True)
    store._dense_search = AsyncMock(return_value=rows+[withdrawn])
    store._sparse_search = AsyncMock(return_value=[])
    session = SimpleNamespace(scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: ["ready"])))
    request = AsyncMock(return_value={"results": [{"index": 5, "relevance_score": .9}, {"index": 0, "relevance_score": .8}]})
    monkeypatch.setattr(reranking, "request_ranking", request)
    result = await store.hybrid_search(session, "query", 2)
    assert result[0]["chunk_id"] == "c5"  # Outside the old pre-rerank Top-2.
    documents = request.await_args.args[1]
    assert len(documents) == 6 and not any("withdrawn" in value for value in documents)


@pytest.mark.asyncio
async def test_disabled_reranking_makes_no_remote_request(monkeypatch):
    monkeypatch.setattr(settings, "rerank_enabled", False)
    request = AsyncMock()
    monkeypatch.setattr(reranking, "request_ranking", request)
    assert await reranking.rerank_candidates("query", candidates(), 2) == candidates()[:2]
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_http_compatible_payload_and_top_n(enabled, monkeypatch):
    seen = []
    async def handle(request):
        import json
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"results": [{"index": 0, "relevance_score": .9}]})
    client_type = httpx.AsyncClient
    monkeypatch.setattr(reranking.httpx, "AsyncClient", lambda **kwargs: client_type(
        **kwargs, transport=httpx.MockTransport(handle)))
    payload = await reranking.request_ranking("query", ["source"], 1)
    assert payload["results"][0]["index"] == 0
    assert seen == [{"model": "qwen3.7-text-rerank", "query": "query", "documents": ["source"],
                     "top_n": 1, "return_documents": False}]


def test_embedding_default_is_unchanged_and_guard_requires_rerank_quota():
    config = Settings(_env_file=None)
    assert config.embedding_model == "qwen3.7-text-embedding-flash"
    quotas = {key: (1, 2) for key in ("embedding", "mcp:global", "mcp:user", "mcp:client", "mcp:recovery",
                                     "external:arxiv", "external:openalex", "external:semantic_scholar")}
    with pytest.raises(ValidationError, match="explicit quotas"):
        Settings(_env_file=None, rerank_enabled=True, rerank_url="https://rerank.test", service_protection_enabled=True, service_protection_limits=quotas)
    assert Settings(_env_file=None, rerank_enabled=True, rerank_url="https://rerank.test", service_protection_enabled=True,
                    service_protection_limits={**quotas, "rerank": (1, 2)})
    with pytest.raises(ValidationError, match="RERANK_URL"):
        Settings(_env_file=None, rerank_enabled=True)


@pytest.mark.asyncio
async def test_paper_withdrawn_during_rerank_is_removed(enabled, monkeypatch):
    store = object.__new__(VectorStore)
    store._collection = "fixture"
    store._client = SimpleNamespace(collection_exists=lambda _: True)
    store._dense_search = AsyncMock(return_value=candidates())
    store._sparse_search = AsyncMock(return_value=[])
    session = SimpleNamespace(scalars=AsyncMock(side_effect=[
        SimpleNamespace(all=lambda: ["p"]), SimpleNamespace(all=lambda: [])]))
    monkeypatch.setattr(reranking, "request_ranking", AsyncMock(return_value={"results": [
        {"index": 2, "relevance_score": .9}, {"index": 0, "relevance_score": .8}]}))
    assert await store.hybrid_search(session, "query", 2) == []
