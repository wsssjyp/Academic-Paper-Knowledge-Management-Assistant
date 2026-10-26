import asyncio
from types import SimpleNamespace

from app.models.orm import Paper, PaperRelation
from app.repositories.paper import PaperRepository


def test_graph_adds_uniform_display_fields_and_preserves_legacy(monkeypatch):
    paper = Paper(paper_id="p1", title="Actual title", filename="p1.pdf", dedup_key="p1", file_hash="hash")
    relation = PaperRelation(source_type="Paper", source_id="p1", target_type="Direction", target_id="RAG", relation_type="BELONGS_TO")
    class Session:
        async def get(self, model, key):
            return paper
        async def execute(self, statement):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [relation]))
    repository = PaperRepository()
    async def resolve(session, edge):
        return {"name": "RAG", "type": "Direction"}
    monkeypatch.setattr(repository, "_resolve_target", resolve)
    graph = asyncio.run(repository.graph_subgraph(Session(), "p1"))
    assert graph["nodes"][0]["title"] == "Actual title"
    assert graph["nodes"][0]["id"] == "Paper:p1"
    assert graph["nodes"][0]["type"] == "Paper"
    assert graph["nodes"][0]["label"] == "Actual title"
    assert graph["nodes"][1]["id"] == "Direction:RAG"
    edge = graph["edges"][0]
    assert edge["source"] == "p1" and edge["target"] == "RAG"
    assert edge["source_id"] == "Paper:p1" and edge["source_label"] == "Actual title"
    assert edge["target_id"] == "Direction:RAG" and edge["target_label"] == "RAG"
