from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.maintenance import graph_release


@pytest.mark.asyncio
@pytest.mark.parametrize("drift", [False, True])
async def test_verify_records_only_clean_scan_of_both_sources(monkeypatch, drift):
    sql = AsyncMock()
    sql.get.return_value = SimpleNamespace(active_generation="legacy", change_sequence=42)
    sql.scalar.return_value = True

    @asynccontextmanager
    async def scope():
        yield sql

    async def constraints(graph, query, *, generation, names):
        assert generation == "g2"
        return [{"name": name} for name in names]

    monkeypatch.setattr(graph_release.settings, "graph_rag_enabled", True)
    monkeypatch.setattr(graph_release.settings, "graph_mirror_generation", "g2")
    monkeypatch.setattr(graph_release, "session_scope", scope)
    monkeypatch.setattr(graph_release, "driver", scope)
    monkeypatch.setattr(graph_release, "_read_candidates", constraints)
    monkeypatch.setattr(graph_release, "ensure_release", AsyncMock())
    pg = AsyncMock(side_effect=[(["a"], {}), ([], {})])
    graph = AsyncMock(return_value=([], {"orphan": "missing_source"} if drift else {}))
    record = AsyncMock()
    monkeypatch.setattr(graph_release, "_find_drift", pg)
    monkeypatch.setattr(graph_release, "_find_orphans", graph)
    monkeypatch.setattr(graph_release, "record_verification", record)

    if drift:
        with pytest.raises(ValueError, match="neo4j reconciliation found differences"):
            await graph_release.verify_generation("g2", page_size=1)
        record.assert_not_awaited()
    else:
        result = await graph_release.verify_generation("g2", page_size=1)
        assert result["scanned"] == {"postgres": 1, "neo4j": 0}
        record.assert_awaited_once_with(sql, "g2", 42)
    assert pg.await_args.args[2] == "a"
    graph.assert_awaited_once()
