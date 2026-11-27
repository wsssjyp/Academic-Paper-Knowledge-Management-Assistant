"""Source-backed method improvement candidates."""

import asyncio
import hashlib
import json

from sqlalchemy import select
from pydantic import ValidationError

from app.config import settings
from app.models.orm import Paper, PaperChunk
from app.models.research import ResearchEntity, ResearchRelation
from app.repositories.paper import chunk_to_dict
from app.services.graph_generation import generation_query
from app.services.graph_retrieval import SEARCHABLE_STATUSES, driver, mentions, normalize
from app.services.research_records import locate_span, resolve_entity, supports_relation

READ = """
MATCH (:ResearchPaper {id: $paper_id})<-[:FROM_PAPER]-(e:ResearchEvidence)
      <-[:SUPPORTED_BY]-(c:ResearchClaim)
RETURN c.id AS claim_id, e.chunk_id AS chunk_id, $paper_id AS paper_id
ORDER BY claim_id
LIMIT 16
"""

NEIGHBORS = """
UNWIND $methods AS name
MATCH (m:ResearchTag {kind: 'method', name: name})
WHERE m.entity_id IS NULL OR m.entity_id IN $entity_ids
CALL (m) {
    MATCH (m)<-[:SUBJECT|OBJECT]-(c:ResearchClaim)-[:SUPPORTED_BY]->
          (e:ResearchEvidence)-[:FROM_PAPER]->(p:ResearchPaper)
    WHERE p.id <> $paper_id AND c.predicate IN ['IMPROVES_ON', 'BASED_ON', 'ADAPTS', 'USES_COMPONENT']
    RETURN c.id AS claim_id, e.chunk_id AS chunk_id, p.id AS paper_id
    LIMIT 8
}
RETURN DISTINCT claim_id, chunk_id, paper_id
LIMIT 48
"""

ENTITY_CLAIMS = """
UNWIND $terms AS term
MATCH (t:ResearchTag)
WHERE t.name = term AND t.kind IN ['method', 'method_alias']
CALL (t, term) {
    MATCH (c:ResearchClaim)-[:SUBJECT|OBJECT|ALIAS_SUBJECT|ALIAS_OBJECT]->(t)
    MATCH (c)-[:SUPPORTED_BY]->(e:ResearchEvidence)-[:FROM_PAPER]->(p:ResearchPaper)
    RETURN c.id AS claim_id, e.chunk_id AS chunk_id, p.id AS paper_id, term AS matched
    ORDER BY claim_id LIMIT 8
}
RETURN DISTINCT claim_id, chunk_id, paper_id, matched
LIMIT 48
"""


def verified_claims(paper, chunks):
    claims = {}
    for raw in (getattr(paper, "research_relations", None) or [])[:64]:
        try:
            record = ResearchRelation.model_validate(raw)
        except (ValidationError, TypeError):
            continue
        chunk = locate_span(record.evidence, chunks, paper.paper_id)
        subject = resolve_entity(record.subject, chunks, paper.paper_id)
        target = resolve_entity(record.object, chunks, paper.paper_id)
        quote = record.evidence.quote
        if chunk is None or not subject or not target or subject["entity_id"] == target["entity_id"]:
            continue
        if not all(mentions(quote, item.mention) for item in (record.subject, record.object)):
            continue
        if not supports_relation(record.predicate, record.subject.mention, record.object.mention, quote):
            continue
        if record.conditions and record.conditions not in quote:
            continue
        digest = hashlib.sha256(chunk.content.encode()).hexdigest()
        revision = (chunk.metadata_json or {}).get("parsing_revision")
        identity = json.dumps([
            paper.paper_id, chunk.chunk_id, revision, digest, subject["entity_id"],
            target["entity_id"], record.predicate, quote,
        ])
        key = hashlib.sha256(identity.encode()).hexdigest()
        claims[key] = {
            "id": key, "subject": normalize(subject["canonical_name"]), "baseline": normalize(target["canonical_name"]),
            "subject_key": subject["name"], "object_key": target["name"],
            "subject_entity_id": subject["entity_id"], "object_entity_id": target["entity_id"],
            "subject_aliases": subject["aliases"], "object_aliases": target["aliases"],
            "subject_version": subject["version"], "object_version": target["version"],
            "quote": quote, "chunk_id": chunk.chunk_id, "content_hash": digest,
            "parse_revision": revision, "predicate": record.predicate,
            "conditions": record.conditions, "kind": "extracted_source_assertion",
        }
    for item in paper.method_improvements or []:
        if not isinstance(item, dict):
            continue
        subject, baseline, quote = (
            item.get(key) for key in ("improved_method", "baseline_method", "evidence_quote")
        )
        if not all(isinstance(value, str) and value.strip() for value in (subject, baseline, quote)):
            continue
        subject, baseline = normalize(subject), normalize(baseline)
        if subject == baseline or not 24 <= len(quote) <= 2000:
            continue
        if not mentions(quote, subject) or not mentions(quote, baseline):
            continue
        subject_entity = resolve_entity(ResearchEntity(name=subject, mention=subject), [], paper.paper_id)
        target_entity = resolve_entity(ResearchEntity(name=baseline, mention=baseline), [], paper.paper_id)
        if not subject_entity or not target_entity or not supports_relation("IMPROVES_ON", subject, baseline, quote):
            continue
        for chunk in chunks:
            if chunk.paper_id != paper.paper_id or quote not in chunk.content:
                continue
            digest = hashlib.sha256(chunk.content.encode()).hexdigest()
            revision = (chunk.metadata_json or {}).get("parsing_revision")
            identity = json.dumps([
                paper.paper_id, chunk.chunk_id, revision, digest, subject, baseline, quote,
            ])
            claim_id = hashlib.sha256(identity.encode()).hexdigest()
            claims[claim_id] = {
                "id": claim_id, "subject": subject, "baseline": baseline,
                "quote": quote, "chunk_id": chunk.chunk_id,
                "content_hash": digest,
                "parse_revision": revision,
                "predicate": "IMPROVES_ON", "kind": "extracted_source_assertion",
                "subject_entity_id": subject_entity["entity_id"],
                "object_entity_id": target_entity["entity_id"],
                "subject_key": subject_entity["name"], "object_key": target_entity["name"],
                "subject_aliases": [subject], "object_aliases": [baseline],
                "subject_version": "", "object_version": "",
            }
            break
    return claims


async def _read_candidates(graph, query, *, generation=None, query_timeout=1, **parameters):
    from neo4j import Query, RoutingControl

    rows, _, _ = await graph.execute_query(
        Query(generation_query(query, generation), timeout=query_timeout), database_=settings.neo4j_database,
        routing_=RoutingControl.READ, **parameters,
    )
    return rows


async def _verify_candidates(session, rows):
    if not rows:
        return {}, {}
    papers = {paper.paper_id: paper for paper in await session.scalars(select(Paper).where(
        Paper.paper_id.in_({row["paper_id"] for row in rows}),
        Paper.status.in_(SEARCHABLE_STATUSES),
    ))}
    from sqlalchemy import or_

    indices = set()
    for paper in papers.values():
        for raw in (getattr(paper, "research_relations", None) or [])[:64]:
            if not isinstance(raw, dict):
                continue
            for span in [raw.get("evidence"), *[
                (raw.get(side) or {}).get("alias_evidence") for side in ("subject", "object")
                if isinstance(raw.get(side), dict)
            ]]:
                if isinstance(span, dict) and isinstance(span.get("chunk_index"), int):
                    indices.add(span["chunk_index"])
    chunks = list(await session.scalars(select(PaperChunk).where(
        PaperChunk.paper_id.in_(papers), or_(
            PaperChunk.chunk_id.in_({row["chunk_id"] for row in rows}),
            PaperChunk.chunk_index.in_(indices),
        ),
    ).order_by(PaperChunk.chunk_index)))
    chunks_by_id = {chunk.chunk_id: chunk for chunk in chunks}
    verified = {
        claim_id: {**claim, "paper_id": paper.paper_id}
        for paper in papers.values()
        for claim_id, claim in verified_claims(paper, chunks).items()
    }
    claims, evidence = {}, {}
    for row in rows:
        claim = verified.get(row["claim_id"])
        if not claim or (claim["paper_id"], claim["chunk_id"]) != (row["paper_id"], row["chunk_id"]):
            continue
        chunk = chunks_by_id[claim["chunk_id"]]
        claims[claim["id"]] = claim
        evidence[chunk.chunk_id] = {**chunk_to_dict(chunk), "title": papers[chunk.paper_id].title}
    return claims, evidence


def _join_paths(anchors, neighbors):
    paths = {}
    for anchor in anchors:
        for neighbor in neighbors:
            if anchor["paper_id"] == neighbor["paper_id"]:
                continue
            for first, second in ((anchor, neighbor), (neighbor, anchor)):
                if any(item.get("predicate") == "COMPARES_WITH" for item in (first, second)):
                    continue
                methods = [first["subject"], first["baseline"], second["baseline"]]
                join = (first["object_entity_id"] == second["subject_entity_id"]
                        if first.get("object_entity_id") and second.get("subject_entity_id")
                        else first["baseline"] == second["subject"])
                identities = [first.get("subject_entity_id", first["subject"]),
                              first.get("object_entity_id", first["baseline"]),
                              second.get("object_entity_id", second["baseline"])]
                if not join or len(set(identities)) != 3:
                    continue
                ids = (first["id"], second["id"])
                paths[ids] = {"claim_ids": list(ids), "methods": methods}
                if "predicate" in first and "predicate" in second:
                    paths[ids].update(predicates=[first["predicate"], second["predicate"]],
                                      implies_transitive_superiority=False)
                if len(paths) == 8:
                    return list(paths.values())
    return list(paths.values())


async def read_lineage(session, paper_id, *, depth=1, generation=None):
    from neo4j.exceptions import DriverError, Neo4jError

    try:
        async with driver() as graph:
            async with asyncio.timeout(1.5):
                rows = await _read_candidates(graph, READ, generation=generation, paper_id=paper_id)
            claims, evidence = await _verify_candidates(session, rows)
            if not claims:
                status = "no_current_evidence" if rows else "no_indexed_evidence"
                return {"status": status, "claims": [], "paths": []}, []
            paths = []
            status = "ready"
            if depth > 1:
                methods = sorted({claim[key] for claim in claims.values() for key in ("subject_key", "object_key")})
                try:
                    async with asyncio.timeout(1.5):
                        neighbors = await _read_candidates(
                            graph, NEIGHBORS, generation=generation, paper_id=paper_id, methods=methods[:8],
                            entity_ids=sorted({claim[key] for claim in claims.values()
                                               for key in ("subject_entity_id", "object_entity_id")})[:16],
                        )
                except (TimeoutError, DriverError, Neo4jError):
                    status = "expansion_unavailable"
                else:
                    other_claims, other_evidence = await _verify_candidates(session, neighbors)
                    paths = _join_paths(claims.values(), other_claims.values())
                    for claim_id in dict.fromkeys(key for path in paths for key in path["claim_ids"]):
                        if claim_id in other_claims:
                            claim = other_claims[claim_id]
                            claims[claim_id] = claim
                            evidence[claim["chunk_id"]] = other_evidence[claim["chunk_id"]]
            return {"status": status, "claims": list(claims.values()), "paths": paths}, list(evidence.values())
    except (TimeoutError, DriverError, Neo4jError):
        return {"status": "graph_unavailable", "claims": [], "paths": []}, []
