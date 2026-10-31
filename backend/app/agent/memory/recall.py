"""Bounded memory selection with PostgreSQL revalidation on every use."""
from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timezone
from typing import Any


def _key_words(query: str) -> list[str]:
    # Exact keys only: this is not an assertion that lexical matches are facts.
    return list(dict.fromkeys([query.strip(), *re.findall(r"[\w.-]+", query)]))[:24]


def _in_scope(row: dict, user_id: str, project_id: str | None, now=None) -> bool:
    """Defense in depth; candidates() performs the authoritative SQL checks."""
    if row.get("user_id") != user_id or row.get("status") != "active":
        return False
    if row.get("scope") == "global":
        if row.get("kind") != "preference" or row.get("project_id") is not None:
            return False
    elif row.get("scope") != "project" or not project_id or row.get("project_id") != project_id:
        return False
    now = now or datetime.now(timezone.utc)
    for key, op in (("valid_from", "after"), ("valid_until", "before")):
        raw = row.get(key)
        if raw:
            try:
                value = datetime.fromisoformat(raw.replace("Z", "+00:00")) if isinstance(raw, str) else raw
                if value.tzinfo is None:
                    return False
                if (op == "after" and now < value) or (op == "before" and now >= value):
                    return False
            except (ValueError, TypeError, AttributeError):
                return False
    return not row.get("forgotten", False)


def select_entries(pinned: list[dict], exact: list[dict], semantic: list[dict], *, char_budget=12000,
                   limit=12) -> dict[str, Any]:
    """Stable priority; never truncate individual facts or silently lose pins."""
    limit = min(max(limit, 0), 12)
    budget = max(0, char_budget)
    selected, seen, omitted_pins = [], set(), []
    used = 0
    for method, rows in (("pinned", pinned), ("exact", exact), ("semantic", semantic)):
        for row in rows:
            identity = str(row["id"])
            if identity in seen:
                continue
            seen.add(identity)
            projected = {key: row.get(key) for key in
                         ("id", "revision", "content", "kind", "scope", "project_id", "fact_key",
                          "pinned", "valid_from", "valid_until", "evidence_ids")}
            projected["method"] = method
            cost = len(json.dumps(projected, ensure_ascii=False, default=str))
            if len(selected) >= limit or used + cost > budget:
                if method == "pinned":
                    omitted_pins.append({"id": row["id"], "revision": row["revision"]})
                continue
            selected.append(projected)
            used += cost
    return {"entries": selected, "selection_chars": used,
            "constraints_overflow": bool(omitted_pins), "omitted_pinned": omitted_pins,
            "references": [{"id": row["id"], "revision": row["revision"], "method": row["method"]}
                           for row in selected]}


async def recall_memory(user_id: str, project_id: str | None, query: str, *, char_budget=12000,
                        fact_keys=None, service=None, index=None, timeout=2.0, limit=12) -> dict[str, Any]:
    """Only vector/embedding failures degrade. Database failures are propagated."""
    if service is None:
        from app.agent.memory.structured import structured_memory
        service = structured_memory
    if index is None:
        from app.agent.memory.index import memory_index
        index = memory_index
    started = time.perf_counter()
    pinned = await service.candidates(user_id, project_id, pinned=True)
    keys = list(dict.fromkeys(fact_keys if fact_keys is not None else _key_words(query)))
    exact = await service.candidates(user_id, project_id, fact_keys=keys) if keys else []
    degraded, reason = False, None
    hits = []
    if query.strip():
        try:
            # One deadline includes both embedding and vector lookup/manifest.
            hits = await asyncio.wait_for(index.search(user_id, project_id, query, limit=40), timeout=timeout)
        except Exception as exc:
            degraded, reason = True, type(exc).__name__
    semantic = []
    if hits:
        identities = list(dict.fromkeys(hit["id"] for hit in hits))
        # Deliberately outside the vector error handler: SQL cannot fail open.
        rows = await service.candidates(user_id, project_id, ids=identities)
        current = {(row["id"], row["revision"]): row for row in rows}
        semantic = [current[(hit["id"], hit["revision"])] for hit in hits
                    if (hit["id"], hit["revision"]) in current]
    valid = lambda rows: [row for row in rows if _in_scope(row, user_id, project_id)]
    selected = select_entries(valid(pinned), valid(exact), valid(semantic), char_budget=char_budget, limit=limit)
    status = "constraints_overflow" if selected["constraints_overflow"] else "degraded" if degraded else "ready"
    return {**selected, "status": status, "degraded": degraded, "degraded_reason": reason,
            "semantic_candidates": len(hits), "latency_ms": round((time.perf_counter() - started) * 1000, 3)}


async def revalidate_memory(user_id: str, project_id: str | None, references: list[dict], *,
                            service=None) -> list[dict]:
    """Resume/model-step guard. An old reference never follows a new revision."""
    if service is None:
        from app.agent.memory.structured import structured_memory
        service = structured_memory
    ids = list(dict.fromkeys(str(ref["id"]) for ref in references if ref.get("id")))
    if not ids:
        return []
    rows = await service.candidates(user_id, project_id, ids=ids)
    current = {(row["id"], row["revision"]): row for row in rows if _in_scope(row, user_id, project_id)}
    result, seen = [], set()
    for ref in references:
        key = (ref.get("id"), ref.get("revision"))
        if key in current and key not in seen:
            result.append({**current[key], "method": ref.get("method", "reference")})
            seen.add(key)
    return result
