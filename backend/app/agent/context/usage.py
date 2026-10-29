"""Provider usage accounting with explicit unknown billing/cache values."""
from __future__ import annotations

from copy import deepcopy
from typing import Any


def usage_record(response: Any = None, *, category: str, elapsed_ms: float = 0,
                 calls: int = 1, estimated_input: int | None = None) -> dict:
    metadata = getattr(response, "usage_metadata", None) or {}
    raw = getattr(response, "response_metadata", None) or {}
    provider = raw.get("token_usage") or raw.get("usage") or {}
    details = metadata.get("input_token_details") or provider.get("prompt_tokens_details") or {}
    input_tokens = metadata.get("input_tokens", provider.get("prompt_tokens"))
    output_tokens = metadata.get("output_tokens", provider.get("completion_tokens"))
    cached = details.get("cache_read", details.get("cached_tokens", provider.get("prompt_cache_hit_tokens")))
    uncached = provider.get("prompt_cache_miss_tokens")
    # A known input total and known cached portion permit this derivation.
    if uncached is None and input_tokens is not None and cached is not None:
        uncached = max(0, input_tokens - cached)
    return {"category": category, "calls": calls, "elapsed_ms": round(elapsed_ms, 3),
            "input_tokens": input_tokens, "output_tokens": output_tokens,
            "total_tokens": metadata.get("total_tokens", provider.get("total_tokens")),
            "cache_hit_tokens": cached, "cache_miss_tokens": uncached,
            "cost": provider.get("cost"), "estimated_input": estimated_input}


def record_usage(state: dict | None, record: dict) -> dict:
    result = deepcopy(state or {})
    rows = result.setdefault("usage", {})
    category = record["category"]
    current = rows.setdefault(category, {"calls": 0, "elapsed_ms": 0})
    current["known_total_tokens"] = current.get("known_total_tokens", 0) + int(record.get("total_tokens") or 0)
    for field in ("calls", "elapsed_ms"):
        current[field] = current.get(field, 0) + (record.get(field) or 0)
    for field in ("input_tokens", "output_tokens", "total_tokens", "cache_hit_tokens", "cache_miss_tokens", "cost"):
        value = record.get(field)
        # Missing usage from any call keeps the aggregate unknown.
        if current["calls"] == (record.get("calls") or 0):
            current[field] = value
        else:
            current[field] = current.get(field) + value if current.get(field) is not None and value is not None else None
    current["last"] = record
    return result
