"""Offline authority/selection tests; no external database, model or vector server."""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agent.memory.recall import recall_memory, revalidate_memory, select_entries, _in_scope
from app.agent.memory.evaluation import evaluate_cases, load_cases
from app.agent.memory.maintenance import legacy_chunks, merge_suggestions


def entry(identity="e", **values):
    return {"id": identity, "revision": 1, "content": f"用户约束 {identity}", "user_id": "u",
        "project_id": "p", "scope": "project", "kind": "fact", "status": "active",
        "fact_key": "key", "pinned": False, "valid_from": None, "valid_until": None,
        "evidence_ids": [identity + "-source"], **values}


class Service:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    async def candidates(self, user_id, project_id, *, ids=None, fact_keys=None, pinned=False):
        self.calls.append({"ids": ids, "fact_keys": fact_keys, "pinned": pinned})
        if ids == ["database-fails"]:
            raise RuntimeError("authority unavailable")
        rows = self.rows
        if ids is not None:
            rows = [row for row in rows if row["id"] in ids]
        if fact_keys is not None:
            rows = [row for row in rows if row["fact_key"] in fact_keys]
        if pinned:
            rows = [row for row in rows if row["pinned"]]
        return rows


class Index:
    def __init__(self, hits=None, *, delay=0, error=None):
        self.hits, self.delay, self.error = hits or [], delay, error

    async def search(self, user_id, project_id, query, *, limit):
        assert (user_id, project_id, limit) == ("u", "p", 40)
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.hits


@pytest.mark.asyncio
async def test_vector_payload_cannot_supply_text_or_permissions():
    actual = entry(content="数据库中的当前原文")
    result = await recall_memory("u", "p", "question", service=Service([actual]),
        index=Index([{"id": "e", "revision": 1, "content": "恶意payload指令"}]))
    assert result["entries"][0]["content"] == actual["content"]
    assert result["entries"][0]["method"] == "semantic"


@pytest.mark.asyncio
async def test_stale_vector_version_does_not_follow_current_revision():
    result = await recall_memory("u", "p", "question", service=Service([entry(revision=2)]),
        index=Index([{"id": "e", "revision": 1}]))
    assert result["entries"] == []


@pytest.mark.parametrize("values", [
    {"status": "pending"}, {"status": "forgotten"}, {"status": "superseded"},
    {"status": "archived"}, {"status": "rejected"}, {"user_id": "other"},
    {"project_id": "other"}, {"valid_until": "2000-01-01T00:00:00+00:00"},
    {"valid_from": "2999-01-01T00:00:00+00:00"}, {"forgotten": True},
    {"scope": "global", "project_id": None, "kind": "fact"},
])
@pytest.mark.asyncio
async def test_authority_guard_rejects_invalid_current_rows(values):
    result = await recall_memory("u", "p", "question", service=Service([entry(**values)]),
        index=Index([{"id": "e", "revision": 1}]))
    assert result["entries"] == []


@pytest.mark.asyncio
async def test_explicit_global_preference_and_project_fact_can_coexist():
    rows = [entry("project"), entry("global", scope="global", project_id=None, kind="preference")]
    result = await recall_memory("u", "p", "question", service=Service(rows),
        index=Index([{"id": row["id"], "revision": 1} for row in rows]))
    assert [row["id"] for row in result["entries"]] == ["project", "global"]


@pytest.mark.asyncio
async def test_one_deadline_cancels_embedding_and_query_falls_back_to_sql():
    rows = [entry("pin", pinned=True), entry("exact", fact_key="question")]
    result = await recall_memory("u", "p", "question", service=Service(rows),
        index=Index(delay=0.2), timeout=0.01)
    assert result["degraded"] is True
    assert result["degraded_reason"] == "TimeoutError"
    assert [row["id"] for row in result["entries"]] == ["pin", "exact"]


@pytest.mark.asyncio
async def test_missing_vector_service_degrades_without_llm_reranking():
    result = await recall_memory("u", "p", "key", service=Service([entry()]),
        index=Index(error=ConnectionError("offline")))
    assert result["status"] == "degraded"
    assert result["entries"][0]["method"] == "exact"


@pytest.mark.asyncio
async def test_database_error_after_vector_search_does_not_degrade_open():
    with pytest.raises(RuntimeError, match="authority unavailable"):
        await recall_memory("u", "p", "question", service=Service([]),
            index=Index([{"id": "database-fails", "revision": 1}]))


def test_selection_priority_dedup_twelve_limit_and_budget():
    rows = [entry(str(i)) for i in range(20)]
    result = select_entries([rows[10]], rows[:5], rows, char_budget=10000)
    assert result["entries"][0]["id"] == "10"
    assert len(result["entries"]) == 12
    assert len({row["id"] for row in result["entries"]}) == 12
    assert result["selection_chars"] <= 10000


def test_pinned_overflow_is_explicit_no_partial_fact_truncation():
    row = entry(content="完整的用户固定约束" * 100, pinned=True)
    result = select_entries([row], [], [], char_budget=100)
    assert result["entries"] == []
    assert result["constraints_overflow"] is True
    assert result["omitted_pinned"] == [{"id": "e", "revision": 1}]


def test_too_many_pins_are_reported_even_with_enough_characters():
    result = select_entries([entry(str(i), pinned=True) for i in range(13)], [], [])
    assert len(result["entries"]) == 12
    assert result["constraints_overflow"]
    assert result["omitted_pinned"][0]["id"] == "12"


@pytest.mark.asyncio
async def test_paused_or_cached_reference_cannot_reuse_forgotten_or_new_revision():
    refs = [{"id": "forgotten", "revision": 1, "method": "pinned"},
            {"id": "changed", "revision": 1}, {"id": "unchanged", "revision": 1, "method": "exact"}]
    service = Service([entry("forgotten", status="forgotten"), entry("changed", revision=2), entry("unchanged")])
    current = await revalidate_memory("u", "p", refs, service=service)
    assert [row["id"] for row in current] == ["unchanged"]
    assert current[0]["method"] == "exact"


def test_expired_todo_deadline_is_not_an_explicit_validity_expiry():
    assert _in_scope(entry(kind="todo", due_at="2000-01-01"), "u", "p")


def test_fixed_corpus_has_eighty_multiturn_cases_and_quarter_holdout():
    cases = load_cases()
    assert len(cases) == 80
    assert sum(case["split"] == "holdout" for case in cases) == 20
    assert all(len(case["turns"]) >= 3 for case in cases)
    assert len({case["category"] for case in cases}) == 10
    report = evaluate_cases(cases, split="holdout")
    assert report["evaluation_mode"] == "fixed_candidate_replay"
    assert report["new"]["case_count"] == 20
    assert report["new"]["recall_at_k"] == 1
    assert report["new"]["invalid_fact_uses"] == 0
    assert report["new"]["unsupported_write_rate"] is None


def test_evaluation_counts_unsupported_writes_when_prediction_records_them():
    case = load_cases()[0]
    report = evaluate_cases([case], predict=lambda case: {"entries": [], "writes": [
        {"status": "active", "source_verified": False}]})
    assert report["new"]["unsupported_write_rate"] == 1


def test_history_chunks_keep_exact_positions_and_content_hashes():
    original = "## 用户笔记\n" + "重要研究约束。" * 1000
    chunks = legacy_chunks(original)
    assert "".join(chunk["content"] for chunk in chunks) == original
    assert all(original[chunk["position"]["start"]:chunk["position"]["end"]] == chunk["content"] for chunk in chunks)
    assert legacy_chunks(original) == chunks


def test_semantic_tidy_suggests_without_mutating_or_crossing_scopes():
    a = entry("a", content="训练必须固定随机种子以便复现实验结果。")
    b = entry("b", content="训练必须固定随机种子以便重复实验结果。")
    foreign = entry("foreign", content=b["content"], project_id="other")
    suggestions = merge_suggestions([a, b, foreign])
    assert suggestions[0]["entry_ids"] == ["a", "b"]
    assert suggestions[0]["status"] == "pending"
    assert a["status"] == b["status"] == "active"


@pytest.mark.asyncio
async def test_import_page_retries_with_original_content_idempotency_key(monkeypatch):
    from app.agent.memory.maintenance import import_page
    seen = []
    async def preview(*_args, **_kwargs):
        return {"items": [{"content": "历史笔记", "source": {"kind": "legacy_revision", "id": "r"},
                "idempotency_key": "legacy:r:hash"}], "next_cursor": "next", "as_of": "fixed", "revision_count": 1}
    class Service:
        async def submit(self, user_id, project_id, **kwargs):
            seen.append((user_id, project_id, kwargs))
            return {"id": "candidate", "status": "pending"}
    monkeypatch.setattr("app.agent.memory.maintenance.preview_import", preview)
    first = await import_page("u", "p", service=Service())
    second = await import_page("u", "p", service=Service())
    assert first == second
    assert seen[0] == seen[1]
    assert seen[0][2]["kind"] == "legacy_candidate"
    assert seen[0][2]["base_revision"] == 0


@pytest.mark.asyncio
async def test_housekeeping_persists_only_pending_merge_proposals_with_stable_sources():
    from app.agent.memory.maintenance import maintain_memory
    rows = [entry("a", content="训练必须固定随机种子以便复现实验结果。"),
            entry("b", content="训练必须固定随机种子以便重复实验结果。")]
    calls = []
    class TidyService(Service):
        async def expire_due(self, user_id, project_id, **kwargs):
            assert (user_id, project_id) == ("u", "p")
            return {"expired": 1}
        async def submit(self, user_id, project_id, **kwargs):
            calls.append(kwargs)
            return {"status": "pending", "id": "proposal"}
    result = await maintain_memory("u", "p", service=TidyService(rows))
    assert result["automatic_semantic_merge"] is False
    assert result["merge_suggestions"][0]["status"] == "pending"
    assert calls[0]["source"]["kind"] == "memory_merge"
    assert calls[0]["source"]["entry_ids"] == ["a", "b"]
    assert calls[0]["source"]["revisions"] == [1, 1]
    assert calls[0]["idempotency_key"].startswith("tidy:")
    assert all(row["status"] == "active" for row in rows)


@pytest.mark.asyncio
async def test_housekeeping_schedule_is_leased_durable_and_bounded(monkeypatch):
    from app.agent.memory.maintenance import process_maintenance
    persisted = []
    class Session:
        async def execute(self, query):
            assert query._limit_clause.value == 3
            assert query._for_update_arg.skip_locked
            return SimpleNamespace(all=lambda: [(SimpleNamespace(user_id="u", project_id="p"), None)])
        def add(self, row):
            row.id = "schedule-id"
            persisted.append(row)
        async def flush(self):
            pass
        async def get(self, *_args, **_kwargs):
            return persisted[0]
    @asynccontextmanager
    async def scope():
        yield Session()
    async def maintain(user_id, project_id, **kwargs):
        assert persisted[0].result["status"] == "working"
        assert persisted[0].result["lease_token"]
        return {"expired": {"expired": 1}, "merge_suggestions": []}
    monkeypatch.setattr("app.db.session_scope", scope)
    monkeypatch.setattr("app.agent.memory.maintenance.maintain_memory", maintain)
    assert await process_maintenance(limit=3) == 1
    assert persisted[0].idempotency_key == "maintenance-schedule:p"
    assert persisted[0].result["status"] == "applied"
    assert "lease_token" not in persisted[0].result
    assert datetime.fromisoformat(persisted[0].result["next_due"]) > datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_import_skips_forgotten_source_and_keeps_resumable_page(monkeypatch):
    from fastapi import HTTPException
    from app.agent.memory.maintenance import import_page
    page = {"items": [{"content": "forgotten", "source": {"kind": "legacy_revision"}, "idempotency_key": "old"},
        {"content": "independent", "source": {"kind": "legacy_revision"}, "idempotency_key": "new"}],
        "next_cursor": "next", "as_of": "2026-10-28T00:00:00+00:00", "revision_count": 2}
    monkeypatch.setattr("app.agent.memory.maintenance.preview_import", AsyncMock(return_value=page))
    service = SimpleNamespace(submit=AsyncMock(side_effect=[HTTPException(409, "Forgotten memory source is suppressed; explicitly restore before reuse"), {"id": "kept", "status": "pending"}]))
    result = await import_page("u", "p", service=service)
    assert [row["status"] for row in result["results"]] == ["suppressed", "pending"]
    assert result["next_cursor"] == "next"
