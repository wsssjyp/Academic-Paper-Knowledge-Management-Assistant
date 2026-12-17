"""Bounded Qwen reranking of already-authorized hybrid candidates."""
import asyncio
import logging
import math
from time import monotonic

import httpx

from app.config import settings
from app.reliability.errors import ReliabilityError
from app.reliability.guards import service_protection
from app.reliability.retry import remaining

logger = logging.getLogger(__name__)


def document_inputs(query, candidates):
    # Bound query/document inputs and aggregate characters, including the query
    # repeated for each document. This is a local budget, not a token estimator.
    count = len(candidates)
    if len(query) > 4000:
        raise ValueError("rerank_query_too_long")
    cap = min(settings.rerank_max_document_chars, settings.rerank_max_request_chars // count - len(query))
    if cap < 256:
        raise ValueError("rerank_input_budget")
    documents = []
    truncated = 0
    for row in candidates:
        content = str(row.get("content") or "")
        text = str(row.get("title") or "") + "\n" + content
        if not content.strip():
            raise ValueError("rerank_empty_document")
        documents.append(text[:cap])
        truncated += len(text) > cap
    return documents, truncated


async def request_ranking(query, documents, top_n):
    key = settings.rerank_api_key or settings.resolved_embedding_api_key
    if not key or not settings.rerank_url:
        raise ValueError("rerank_not_configured")
    timeout = min(settings.rerank_timeout_seconds, remaining(settings.rerank_timeout_seconds))
    async with asyncio.timeout(timeout), service_protection.protect("rerank"):
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            response = await client.post(settings.rerank_url,
                headers={"Authorization": f"Bearer {key}"},
                json={"model": settings.rerank_model, "query": query, "documents": documents,
                      "top_n": top_n, "return_documents": False})
            response.raise_for_status()
            return response.json()


def checked_results(payload, count, top_n):
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list) or len(results) != top_n:
        raise ValueError("rerank_invalid_response")
    seen = set()
    for row in results:
        if not isinstance(row, dict):
            raise ValueError("rerank_invalid_response")
        index, score = row.get("index"), row.get("relevance_score")
        if (type(index) is not int or not 0 <= index < count or index in seen
                or type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 1):
            raise ValueError("rerank_invalid_response")
        seen.add(index)
    return sorted(results, key=lambda item: (-item["relevance_score"], item["index"]))


async def rerank_candidates(query, candidates, k):
    if not settings.rerank_enabled or not candidates:
        return candidates[:k]
    base = {"model": settings.rerank_model, "stage": "hybrid_candidates", "candidate_count": len(candidates)}
    if len(candidates) == 1:
        return [{**candidates[0], "rerank": {**base, "status": "not_needed"}}][:k]
    started = monotonic()
    try:
        documents, truncated = document_inputs(query, candidates)
        payload = await request_ranking(query, documents, min(k, len(candidates)))
        ranked = checked_results(payload, len(candidates), min(k, len(candidates)))
    except Exception as exc:
        if isinstance(exc, ReliabilityError) and exc.detail.code == "budget_exhausted":
            raise
        reason = (exc.detail.code if isinstance(exc, ReliabilityError) else
                  "timeout" if isinstance(exc, (TimeoutError, httpx.TimeoutException)) else
                  "http_error" if isinstance(exc, httpx.HTTPStatusError) else
                  str(exc) if isinstance(exc, ValueError) and str(exc).startswith("rerank_") else "service_error")
        logger.warning("rerank_degraded reason=%s error_type=%s", reason, type(exc).__name__)
        return [{**row, "rerank": {**base, "status": "degraded", "reason": reason,
                 "elapsed_ms": round((monotonic() - started) * 1000)}} for row in candidates[:k]]
    metadata = {**base, "status": "applied", "truncated_documents": truncated,
                "input_chars": sum(len(query) + len(document) for document in documents),
                "elapsed_ms": round((monotonic() - started) * 1000)}
    if isinstance(payload.get("model"), str):
        metadata["response_model"] = payload["model"][:160]
    usage = payload.get("usage") or {}
    if isinstance(usage, dict) and type(usage.get("total_tokens")) is int:
        metadata["usage_tokens"] = usage["total_tokens"]
    return [{**candidates[item["index"]], "rrf_score": candidates[item["index"]].get("score"),
        "rrf_rank": candidates[item["index"]].get("rank"), "rank": rank,
        "score": item["relevance_score"], "rerank_score": item["relevance_score"], "rerank": metadata}
        for rank, item in enumerate(ranked, 1)]
