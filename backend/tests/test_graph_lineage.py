from types import SimpleNamespace

from app.services.graph_lineage import _join_paths, verified_claims


def test_claim_requires_exact_quote_from_current_source():
    quote = "FastBERT improves on BERT by reducing latency."
    paper = SimpleNamespace(paper_id="paper", method_improvements=[
        dict(improved_method="FastBERT", baseline_method="BERT", evidence_quote=quote),
    ])
    chunk = SimpleNamespace(paper_id="other", chunk_id="chunk", content=quote, metadata_json={})
    assert not verified_claims(paper, [chunk])
    chunk.paper_id = "paper"
    chunk.content = quote.replace("reducing", "increasing")
    assert not verified_claims(paper, [chunk])
    chunk.content = quote
    claims = verified_claims(paper, [chunk])
    assert [claim["quote"] for claim in claims.values()] == [quote]
    chunk.metadata_json = {"parsing_revision": "next"}
    assert claims.keys().isdisjoint(verified_claims(paper, [chunk]))


def test_lineage_joins_only_directed_acyclic_claims_from_distinct_papers():
    def claim(key, paper, subject, baseline):
        return dict(id=key, paper_id=paper, subject=subject, baseline=baseline)

    anchor = claim("anchor", "a", "new", "middle")
    paths = _join_paths([anchor], [
        claim("earlier", "b", "middle", "old"),
        claim("later", "c", "newest", "new"),
        claim("same", "a", "middle", "old"),
        claim("cycle", "b", "middle", "new"),
        claim("parallel", "c", "other", "middle"),
    ])
    assert paths == [
        {"claim_ids": ["anchor", "earlier"], "methods": ["new", "middle", "old"]},
        {"claim_ids": ["later", "anchor"], "methods": ["newest", "new", "middle"]},
    ]
