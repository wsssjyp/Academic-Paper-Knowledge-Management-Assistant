from types import SimpleNamespace

import pytest

from app.models.paper import ParsedPaper, TagSet
from app.services.graph_store import GraphStore


class FakeResult:
    def __init__(self, record):
        self._record = record

    async def single(self):
        return self._record

    async def data(self):
        return [self._record] if self._record is not None else []


class FakeSession:
    def __init__(self, driver):
        self._driver = driver

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def run(self, query, **parameters):
        self._driver.queries.append((query, parameters))
        return self._driver.result

    async def execute_write(self, transaction, paper, tags):
        self._driver.sessions.append(self)
        await transaction(self, paper, tags)


class FakeDriver:
    def __init__(self, result=None):
        self.sessions = []
        self.queries = []
        self.result = FakeResult(result)

    def session(self):
        session = FakeSession(self)
        self.sessions.append(session)
        return session


@pytest.mark.asyncio
async def test_get_paper_subgraph_returns_paper_and_edges() -> None:
    record = {
        "p": SimpleNamespace(items=lambda: {"paper_id": "1706.03762"}),
        "edges": [
            {
                "type": "PROPOSES",
                "target": SimpleNamespace(items=lambda: {"name": "Transformer"}),
            },
            {"type": "ACHIEVES", "target": None},
        ],
    }
    store = GraphStore.__new__(GraphStore)
    store._driver = FakeDriver(record)

    subgraph = await store.get_paper_subgraph("1706.03762")

    assert subgraph["paper"] == {"paper_id": "1706.03762"}
    assert subgraph["edges"] == [
        {"type": "PROPOSES", "target": {"name": "Transformer"}}
    ]


@pytest.mark.asyncio
async def test_create_paper_writes_full_tag_schema() -> None:
    paper = ParsedPaper(
        paper_id="1706.03762",
        title="Attention Is All You Need",
        authors=["Ashish Vaswani"],
        abstract="Sequence transduction with attention.",
        filename="1706.03762.pdf",
    )
    tags = TagSet(
        directions=["Natural Language Processing"],
        proposed_methods=["Transformer"],
        compared_methods=["LSTM"],
        datasets=["WMT14"],
        innovations=["Removes recurrence in favor of attention"],
        results=[{"metric_name": "BLEU", "value": "28.4", "dataset": "WMT14"}],
        method_improvements=[
            {
                "improved_method": "Transformer",
                "baseline_method": "LSTM",
                "description": "Parallel attention outperforms recurrence",
            }
        ],
    )
    store = GraphStore.__new__(GraphStore)
    store._driver = FakeDriver()

    await store.create_paper(paper, tags)

    queries = [query for query, _ in store._driver.queries]
    assert any("MERGE (p:Paper {paper_id: $paper_id})" in q for q in queries)
    assert any("BELONGS_TO" in q for q in queries)
    assert any("PROPOSES" in q for q in queries)
    assert any("COMPARES_WITH" in q for q in queries)
    assert any("EVALUATED_ON" in q for q in queries)
    assert any("HAS_INNOVATION" in q and "summary: $summary" in q for q in queries)
    assert any("ACHIEVES" in q and "ON_DATASET" in q for q in queries)
    assert any("IMPROVES_ON" in q for q in queries)


@pytest.mark.asyncio
async def test_get_paper_subgraph_returns_empty_for_unknown_paper() -> None:
    store = GraphStore.__new__(GraphStore)
    store._driver = FakeDriver(None)

    subgraph = await store.get_paper_subgraph("unknown")

    assert subgraph == {"paper": None, "edges": []}


@pytest.mark.asyncio
async def test_search_by_direction_returns_paper_dicts() -> None:
    record = {"p": SimpleNamespace(items=lambda: {"paper_id": "p1"})}
    store = GraphStore.__new__(GraphStore)
    store._driver = FakeDriver(record)

    papers = await store.search_by_direction("Natural Language Processing")

    assert papers == [{"paper_id": "p1"}]


@pytest.mark.asyncio
async def test_get_research_context_serializes_first_and_second_hops() -> None:
    paper = SimpleNamespace(items=lambda: {"paper_id": "1706.03762"})
    method = SimpleNamespace(items=lambda: {"name": "Transformer"})
    result = SimpleNamespace(items=lambda: {"metric_name": "BLEU", "value": "28.4"})
    dataset = SimpleNamespace(items=lambda: {"name": "WMT14"})

    first_rel = SimpleNamespace(
        type="PROPOSES",
        start_node=paper,
        end_node=method,
    )
    second_rel = SimpleNamespace(
        type="ON_DATASET",
        start_node=result,
        end_node=dataset,
    )
    record = {
        "p": paper,
        "first_edges": [first_rel, None],
        "first_nodes": [paper, method, None],
        "second_edges": [second_rel, None],
        "second_nodes": [result, dataset, method],
    }
    store = GraphStore.__new__(GraphStore)
    store._driver = FakeDriver(record)

    context = await store.get_research_context("1706.03762")

    assert context["paper"] == {"paper_id": "1706.03762"}
    assert context["edges"] == [
        {
            "type": "PROPOSES",
            "source": {"paper_id": "1706.03762"},
            "target": {"name": "Transformer"},
        },
        {
            "type": "ON_DATASET",
            "source": {"metric_name": "BLEU", "value": "28.4"},
            "target": {"name": "WMT14"},
        },
    ]
    assert context["nodes"] == [
        {"paper_id": "1706.03762"},
        {"name": "Transformer"},
        {"metric_name": "BLEU", "value": "28.4"},
        {"name": "WMT14"},
    ]


@pytest.mark.asyncio
async def test_get_research_context_returns_empty_for_unknown_paper() -> None:
    store = GraphStore.__new__(GraphStore)
    store._driver = FakeDriver(None)

    context = await store.get_research_context("unknown")

    assert context == {"paper": None, "edges": [], "nodes": []}


@pytest.mark.asyncio
async def test_find_paper_by_dedup_key_returns_existing_paper() -> None:
    record = {
        "p": SimpleNamespace(items=lambda: {"paper_id": "existing-paper"})
    }
    store = GraphStore.__new__(GraphStore)
    store._driver = FakeDriver(record)

    paper = await store.find_paper_by_dedup_key("existing-paper")

    assert paper == {"paper_id": "existing-paper"}


@pytest.mark.asyncio
async def test_find_paper_by_dedup_key_returns_none_when_missing() -> None:
    store = GraphStore.__new__(GraphStore)
    store._driver = FakeDriver(None)

    paper = await store.find_paper_by_dedup_key("missing")

    assert paper is None
