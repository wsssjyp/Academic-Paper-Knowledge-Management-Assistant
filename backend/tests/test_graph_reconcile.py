from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from app.maintenance import graph_reconcile


def test_detects_missing_projection_and_damaged_claim_edges():
    tags = {("method", "new")}
    claim = dict(id="a", chunk_id="c", subject="new", baseline="old", predicate="IMPROVES_ON")
    actual = {"tags": [["method", "new"]], "claims": [["a", "c", "new", "old", "IMPROVES_ON"]]}
    assert graph_reconcile.difference(tags, [claim], None) == "missing_projection"
    assert graph_reconcile.difference(tags, [claim], actual) is None
    assert graph_reconcile.difference(tags, [claim], {**actual, "tags": []}) == "tag_mismatch"
    assert graph_reconcile.difference(tags, [claim], {
        **actual, "claims": [["a", "c", "new", None, "IMPROVES_ON"]],
    }) == "claim_mismatch"


def test_reconciliation_checks_alias_edges_and_stable_entity_ids():
    claim = dict(id="a", chunk_id="c", subject="new", baseline="old", predicate="BASED_ON",
                 subject_entity_id="new-id", object_entity_id="old-id",
                 subject_aliases=["new"], object_aliases=["old", "older"])
    actual = dict(tags=[], claims=[["a", "c", "new", "old", "BASED_ON", "new-id", "old-id", ["new"], ["old", "older"]]])
    assert graph_reconcile.difference([], [claim], actual) is None
    actual["claims"][0][-1] = ["old"]
    assert graph_reconcile.difference([], [claim], actual) == "claim_mismatch"


@pytest.mark.asyncio
async def test_preview_is_read_only_and_apply_queues_only_repairs(monkeypatch):
    @asynccontextmanager
    async def context():
        yield connection

    connection = AsyncMock()
    connection.get.return_value = None
    monkeypatch.setattr(graph_reconcile, "driver", context)
    monkeypatch.setattr(graph_reconcile, "session_scope", context)
    monkeypatch.setattr(graph_reconcile.settings, "graph_rag_enabled", True)
    scan = AsyncMock(return_value=(["a", "b"], {"a": "missing_source"}))
    enqueue = AsyncMock()
    monkeypatch.setattr(graph_reconcile, "_find_orphans", scan)
    monkeypatch.setattr(graph_reconcile, "enqueue_projection", enqueue)
    preview = await graph_reconcile.reconcile("neo4j", "", 2)
    assert preview["next_cursor"] == "b"
    enqueue.assert_not_awaited()
    applied = await graph_reconcile.reconcile("neo4j", "", 2, apply=True)
    enqueue.assert_awaited_once_with(connection, "a")
    assert applied["repairs"] == preview["repairs"]
