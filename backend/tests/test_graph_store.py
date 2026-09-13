import json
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
async def test_get_paper_subgraph_returns_paper_and_edges_with_method_count() -> None:
    improvements = [
        {
            "improved_method": "Transformer",
            "baseline_method": "LSTM",
            "description": "better parallelization",
        }
    ]
    record = {
        "p": SimpleNamespace(
            items=lambda: {
                "paper_id": "1706.03762",
                "method_improvements": json.dumps(improvements),
            }
        ),
        "edges": [
            {
                "type": "PROPOSES",
                "target": SimpleNamespace(items=lambda: {"name": "Transformer"}),
                "paper_count": 12,
            },
            {
                "type": "BELONGS_TO",
                "target": SimpleNamespace(
                    items=lambda: {"name": "Natural Language Processing"}
                ),
                "paper_count": None,
            },
            {
                "type": "ACHIEVES",
                "target": SimpleNamespace(items=lambda: {"value": "legacy"}),
                "paper_count": None,
            },
            {"type": "IMPROVES_ON", "target": None},
        ],
    }
    store = GraphStore.__new__(GraphStore)
    store._driver = FakeDriver(record)

    subgraph = await store.get_paper_subgraph("1706.03762")

    assert subgraph["paper"] == {
        "paper_id": "1706.03762",
        "method_improvements": improvements,
    }
    assert subgraph["edges"] == [
        {
            "type": "PROPOSES",
            "target": {"name": "Transformer", "paper_count": 12},
        },
        {
            "type": "BELONGS_TO",
            "target": {"name": "Natural Language Processing"},
        },
    ]
    query = store._driver.queries[0][0]
    assert "paper_count" in query
    assert "WHERE type(r) IN" in query
    assert "PROPOSES|COMPARES_WITH" in query
    assert "target:Method" in query
    assert "WITH n, p" in query
    assert "other <> p" in query


def test_serialize_edge_target_handles_null_direction_and_method() -> None:
    assert (
        GraphStore._serialize_edge_target(
            {"type": "IMPROVES_ON", "target": None, "paper_count": 3}
        )
        is None
    )
    assert GraphStore._serialize_edge_target(
        {
            "type": "BELONGS_TO",
            "target": SimpleNamespace(items=lambda: {"name": "NLP"}),
            "paper_count": 2,
        }
    ) == {"name": "NLP"}
    assert GraphStore._serialize_edge_target(
        {
            "type": "COMPARES_WITH",
            "target": SimpleNamespace(items=lambda: {"name": "LSTM"}),
            "paper_count": 4,
        }
    ) == {"name": "LSTM", "paper_count": 4}


@pytest.mark.asyncio
async def test_method_paper_count_excludes_current_paper() -> None:
    record = {
        "p": SimpleNamespace(items=lambda: {"paper_id": "p-current"}),
        "edges": [
            {
                "type": "PROPOSES",
                "target": SimpleNamespace(items=lambda: {"name": "Transformer"}),
                # The current paper is the only reference, so the query
                # counts zero other Paper nodes.
                "paper_count": 0,
            }
        ],
    }
    store = GraphStore.__new__(GraphStore)
    store._driver = FakeDriver(record)

    subgraph = await store.get_paper_subgraph("p-current")

    assert subgraph["edges"] == [
        {
            "type": "PROPOSES",
            "target": {"name": "Transformer", "paper_count": 0},
        }
    ]
    query = store._driver.queries[0][0]
    assert "WITH n, p" in query
    assert "other <> p" in query


@pytest.mark.asyncio
async def test_create_paper_writes_v2_properties_and_no_legacy_nodes() -> None:
    paper = ParsedPaper(
        paper_id="1706.03762",
        title="Attention Is All You Need",
        authors=["Ashish Vaswani"],
        abstract="Sequence transduction with attention.",
        filename="1706.03762.pdf",
    )
    tags = TagSet(
        raw_keywords=["NLP", "Transformer"],
        directions=["NLP", "Natural Language Processing"],
        proposed_methods=[
            "Transformer",
            "transformer",
            "Deep Learning",
            "Model",
        ],
        compared_methods=["LSTM", "Neural Network"],
        datasets=["WMT14"],
        innovations=["Removes recurrence in favor of attention"],
        result_summaries=["WMT14 | BLEU | 28.4"],
        results=[{"metric_name": "BLEU", "value": "28.4", "dataset": "WMT14"}],
        method_improvements=[
            {
                "improved_method": "Transformer",
                "baseline_method": "LSTM",
                "description": "Parallel attention outperforms recurrence",
            },
            {
                "improved_method": "Transformer",
                "baseline_method": "BERT",
                "description": "BERT is not part of this paper's final methods",
            },
        ],
    )
    store = GraphStore.__new__(GraphStore)
    store._driver = FakeDriver()

    await store.create_paper(paper, tags)

    queries = [query for query, _ in store._driver.queries]
    paper_query, paper_params = store._driver.queries[0]
    assert "p.raw_keywords = $raw_keywords" in paper_query
    assert "p.directions = $directions" in paper_query
    assert "p.proposed_methods = $proposed_methods" in paper_query
    assert "p.compared_methods = $compared_methods" in paper_query
    assert "p.innovations = $innovations" in paper_query
    assert "p.datasets = $datasets" in paper_query
    assert "p.result_summaries = $result_summaries" in paper_query
    assert "p.method_improvements = $method_improvements" in paper_query
    assert paper_params["directions"] == ["Natural Language Processing"]
    assert paper_params["proposed_methods"] == ["Transformer"]
    assert paper_params["compared_methods"] == ["LSTM"]
    assert paper_params["result_summaries"] == ["WMT14 | BLEU | 28.4"]
    assert isinstance(paper_params["method_improvements"], str)
    assert json.loads(paper_params["method_improvements"]) == [
        {
            "improved_method": "Transformer",
            "baseline_method": "LSTM",
            "description": "Parallel attention outperforms recurrence",
        },
        {
            "improved_method": "Transformer",
            "baseline_method": "BERT",
            "description": "BERT is not part of this paper's final methods",
        },
    ]

    assert any("BELONGS_TO" in query for query in queries)
    assert any("PROPOSES" in query for query in queries)
    assert any("COMPARES_WITH" in query for query in queries)
    assert sum("IMPROVES_ON" in query for query in queries) == 1
    improve_query, improve_params = next(
        (query, params)
        for query, params in store._driver.queries
        if "IMPROVES_ON" in query
    )
    assert "MATCH (improved:Method" in improve_query
    assert "MATCH (baseline:Method" in improve_query
    assert improve_params == {
        "improved": "Transformer",
        "baseline": "LSTM",
    }

    combined = "\n".join(queries)
    assert ":Dataset" not in combined
    assert ":Innovation" not in combined
    assert ":Result" not in combined
    assert "EVALUATED_ON" not in combined
    assert "HAS_INNOVATION" not in combined
    assert "ACHIEVES" not in combined
    assert "ON_DATASET" not in combined


def test_graph_normalize_improvements_discards_nullable_methods() -> None:
    assert GraphStore._normalize_improvements(None) == []
    assert GraphStore._normalize_improvements(
        [
            {
                "improved_method": None,
                "baseline_method": "LSTM",
                "description": "invalid",
            },
            {
                "improved_method": "BERT",
                "baseline_method": None,
                "description": "invalid",
            },
            {
                "improved_method": "Transformer",
                "baseline_method": "LSTM",
                "description": None,
            },
        ]
    ) == [
        {
            "improved_method": "Transformer",
            "baseline_method": "LSTM",
            "description": "",
        }
    ]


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
async def test_get_research_context_serializes_v2_relationships() -> None:
    improvements = [
        {
            "improved_method": "Transformer",
            "baseline_method": "LSTM",
            "description": "better parallelization",
        }
    ]
    paper = SimpleNamespace(
        items=lambda: {
            "paper_id": "1706.03762",
            "method_improvements": json.dumps(improvements),
        }
    )
    method = SimpleNamespace(items=lambda: {"name": "Transformer"})
    baseline = SimpleNamespace(items=lambda: {"name": "LSTM"})

    first_rel = SimpleNamespace(
        type="PROPOSES",
        start_node=paper,
        end_node=method,
    )
    second_rel = SimpleNamespace(
        type="IMPROVES_ON",
        start_node=method,
        end_node=baseline,
    )
    record = {
        "p": paper,
        "first_edges": [first_rel, None],
        "first_nodes": [paper, method, None],
        "second_edges": [second_rel, None],
        "second_nodes": [baseline, method],
    }
    store = GraphStore.__new__(GraphStore)
    store._driver = FakeDriver(record)

    context = await store.get_research_context("1706.03762")

    assert context["paper"] == {
        "paper_id": "1706.03762",
        "method_improvements": improvements,
    }
    assert context["edges"] == [
        {
            "type": "PROPOSES",
            "source": {
                "paper_id": "1706.03762",
                "method_improvements": improvements,
            },
            "target": {"name": "Transformer"},
        },
        {
            "type": "IMPROVES_ON",
            "source": {"name": "Transformer"},
            "target": {"name": "LSTM"},
        },
    ]
    assert context["nodes"] == [
        {
            "paper_id": "1706.03762",
            "method_improvements": improvements,
        },
        {"name": "Transformer"},
        {"name": "LSTM"},
    ]


@pytest.mark.asyncio
async def test_get_research_context_returns_empty_for_unknown_paper() -> None:
    store = GraphStore.__new__(GraphStore)
    store._driver = FakeDriver(None)

    context = await store.get_research_context("unknown")

    assert context == {"paper": None, "edges": [], "nodes": []}


@pytest.mark.asyncio
async def test_list_papers_returns_nested_v2_tags() -> None:
    record = {
        "p": SimpleNamespace(
            items=lambda: {
                "paper_id": "p1",
                "title": "Paper",
                "directions": ["NLP"],
                "proposed_methods": ["Transformer"],
                "compared_methods": ["LSTM"],
                "datasets": ["WMT14"],
                "innovations": ["attention"],
                "result_summaries": ["WMT14 | BLEU | 28.4"],
                "raw_keywords": ["NLP"],
                "method_improvements": json.dumps(
                    [
                        {
                            "improved_method": "Transformer",
                            "baseline_method": "LSTM",
                            "description": "better parallelization",
                        }
                    ]
                ),
            }
        )
    }
    store = GraphStore.__new__(GraphStore)
    store._driver = FakeDriver(record)

    papers = await store.list_papers()

    assert papers[0]["tags"] == {
        "directions": ["Natural Language Processing"],
        "proposed_methods": ["Transformer"],
        "compared_methods": ["LSTM"],
        "datasets": ["WMT14"],
        "innovations": ["attention"],
        "result_summaries": ["WMT14 | BLEU | 28.4"],
        "raw_keywords": ["NLP"],
        "results": [],
        "method_improvements": [
            {
                "improved_method": "Transformer",
                "baseline_method": "LSTM",
                "description": "better parallelization",
            }
        ],
    }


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
