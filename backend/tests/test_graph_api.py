import fitz
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.paper import TagSet
from app.services.graph_store import graph_store
from app.services.parser import parse_pdf
from app.services.vector_store import vector_store


@pytest.fixture
def client(monkeypatch):
    async def fake_init_schema():
        return None

    def fake_init_collection():
        return None

    monkeypatch.setattr("app.services.graph_store.graph_store.init_schema", fake_init_schema)
    monkeypatch.setattr(
        "app.services.vector_store.vector_store.init_collection", fake_init_collection
    )
    with TestClient(app) as test_client:
        yield test_client


def test_upload_pipeline_writes_graph_and_vector(
    client, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr("app.config.settings.upload_dir", str(tmp_path))

    async def fake_find_paper(_dedup_key):
        return None

    monkeypatch.setattr(
        "app.services.graph_store.graph_store.find_paper_by_dedup_key",
        fake_find_paper,
    )

    pdf_path = tmp_path / "phase3.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Phase 3 Pipeline Paper\nTest Author\nAbstract text")
    doc.save(pdf_path)
    doc.close()

    graph_calls = []
    vector_calls = []

    def fake_extract_tags(paper):
        return TagSet(
            raw_keywords=["NLP"],
            directions=["Natural Language Processing"],
            proposed_methods=["Transformer"],
            datasets=["WMT14"],
            result_summaries=["WMT14 | BLEU | 28.4"],
        )

    async def fake_create_paper(paper, tags):
        graph_calls.append((paper, tags))

    def fake_index_paper(paper):
        vector_calls.append(paper)

    monkeypatch.setattr("app.services.tag_extractor.extract_tags", fake_extract_tags)
    monkeypatch.setattr("app.services.graph_store.graph_store.create_paper", fake_create_paper)
    monkeypatch.setattr("app.services.vector_store.vector_store.index_paper", fake_index_paper)

    with pdf_path.open("rb") as pdf_file:
        response = client.post(
            "/api/papers/upload",
            files={"file": ("phase3.pdf", pdf_file, "application/pdf")},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["tags"]["directions"] == ["Natural Language Processing"]
    assert body["tags"]["raw_keywords"] == ["NLP"]
    assert body["tags"]["result_summaries"] == ["WMT14 | BLEU | 28.4"]
    assert len(graph_calls) == 1
    assert len(vector_calls) == 1
    assert graph_calls[0][0].paper_id == body["paper_id"]
    assert (tmp_path / f"{body['paper_id']}.pdf").exists()


def test_upload_duplicate_detected_from_persisted_graph(
    client, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr("app.config.settings.upload_dir", str(tmp_path))

    async def fake_find_paper(_dedup_key):
        return {"paper_id": "existing-paper"}

    monkeypatch.setattr(
        "app.services.graph_store.graph_store.find_paper_by_dedup_key",
        fake_find_paper,
    )

    pdf_path = tmp_path / "duplicate.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Duplicate Paper\nTest Author\nAbstract text")
    doc.save(pdf_path)
    doc.close()

    with pdf_path.open("rb") as pdf_file:
        response = client.post(
            "/api/papers/upload",
            files={"file": ("duplicate.pdf", pdf_file, "application/pdf")},
        )

    assert response.status_code == 400
    assert "existing-paper" in response.json()["detail"]


def test_upload_duplicate_detected_from_existing_file(
    client, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr("app.config.settings.upload_dir", str(tmp_path))

    async def fake_find_paper(_dedup_key):
        return None

    monkeypatch.setattr(
        "app.services.graph_store.graph_store.find_paper_by_dedup_key",
        fake_find_paper,
    )

    pdf_path = tmp_path / "existing.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Existing Duplicate Paper\nTest Author\nAbstract")
    doc.save(pdf_path)
    doc.close()

    paper = parse_pdf(pdf_path)
    (tmp_path / f"{paper.paper_id}.pdf").write_bytes(pdf_path.read_bytes())

    with pdf_path.open("rb") as pdf_file:
        response = client.post(
            "/api/papers/upload",
            files={"file": ("existing.pdf", pdf_file, "application/pdf")},
        )

    assert response.status_code == 400
    assert paper.paper_id in response.json()["detail"]


def test_graph_subgraph_endpoint(monkeypatch, client) -> None:
    async def fake_subgraph(paper_id):
        return {
            "paper": {"paper_id": paper_id, "title": "Attention Is All You Need"},
            "edges": [
                {
                    "type": "PROPOSES",
                    "target": {"name": "Transformer", "paper_count": 12},
                }
            ],
        }

    monkeypatch.setattr(
        "app.services.graph_store.graph_store.get_paper_subgraph", fake_subgraph
    )

    response = client.get("/api/graph/subgraph/1706.03762")

    assert response.status_code == 200
    body = response.json()
    assert body["paper"]["paper_id"] == "1706.03762"
    assert body["edges"] == [
        {
            "type": "PROPOSES",
            "target": {"name": "Transformer", "paper_count": 12},
        }
    ]


def test_graph_subgraph_endpoint_returns_404_for_unknown_paper(
    monkeypatch, client
) -> None:
    async def fake_subgraph(_paper_id):
        return {"paper": None, "edges": []}

    monkeypatch.setattr(
        "app.services.graph_store.graph_store.get_paper_subgraph", fake_subgraph
    )

    response = client.get("/api/graph/subgraph/missing")

    assert response.status_code == 404
    assert response.json()["detail"] == "Paper not found: missing"


def test_list_papers_endpoint(monkeypatch, client) -> None:
    papers = [
        {
            "paper_id": "1706.03762",
            "title": "Attention Is All You Need",
            "authors": ["Ashish Vaswani"],
            "year": 2017,
            "abstract": "Sequence transduction with attention.",
            "arxiv_id": "1706.03762",
            "filename": "1706.03762.pdf",
            "tags": {
                "directions": ["Natural Language Processing"],
                "proposed_methods": ["Transformer"],
                "compared_methods": ["LSTM"],
                "datasets": ["WMT14"],
                "innovations": ["self-attention"],
                "result_summaries": ["WMT14 | BLEU | 28.4"],
                "raw_keywords": ["NLP"],
                "results": [],
                "method_improvements": [],
            },
        }
    ]

    async def fake_list_papers():
        return papers

    monkeypatch.setattr(
        "app.services.graph_store.graph_store.list_papers", fake_list_papers
    )

    response = client.get("/api/papers")

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["paper_id"] == papers[0]["paper_id"]
    assert body[0]["title"] == papers[0]["title"]
    assert body[0]["filename"] == papers[0]["filename"]
    assert body[0]["tags"]["directions"] == ["Natural Language Processing"]
    assert body[0]["tags"]["compared_methods"] == ["LSTM"]
    assert body[0]["tags"]["result_summaries"] == ["WMT14 | BLEU | 28.4"]
    assert body[0]["tags"]["raw_keywords"] == ["NLP"]
