"""Preview or queue repairs for one page of the shared paper graph."""

import argparse
import asyncio
import json
from collections import Counter

from sqlalchemy import select

from app.config import settings
from app.db import session_scope
from app.models.orm import GraphRelease, Paper
from app.services.graph_generation import validate_generation, write_generations
from app.services.graph_lineage import _read_candidates
from app.services.graph_projection import projection_claims
from app.services.graph_retrieval import SEARCHABLE_STATUSES, driver, tags
from app.services.graph_sync import enqueue_projection

READ_PROJECTIONS = """
UNWIND $ids AS id
MATCH (p:ResearchPaper {id: id})
CALL (p) {
    MATCH (p)-[:RESEARCH_TAG]->(t:ResearchTag)
    RETURN collect([t.kind, t.name]) AS tags
}
CALL (p) {
    MATCH (p)<-[:FROM_PAPER]-(e:ResearchEvidence)
    OPTIONAL MATCH (e)<-[:SUPPORTED_BY]-(c:ResearchClaim)
    OPTIONAL MATCH (c)-[:SUBJECT]->(s:ResearchTag {kind: 'method'})
    OPTIONAL MATCH (c)-[:OBJECT]->(b:ResearchTag {kind: 'method'})
    CALL (c) {
        OPTIONAL MATCH (c)-[:ALIAS_SUBJECT]->(a:ResearchTag)
        WITH a ORDER BY a.name
        RETURN collect(a.name) AS subject_aliases
    }
    CALL (c) {
        OPTIONAL MATCH (c)-[:ALIAS_OBJECT]->(a:ResearchTag)
        WITH a ORDER BY a.name
        RETURN collect(a.name) AS object_aliases
    }
    RETURN collect([c.id, e.chunk_id, s.name, b.name, c.predicate,
                    s.entity_id, b.entity_id, subject_aliases, object_aliases]) AS claims
}
RETURN id, tags, claims
"""

SCAN_GRAPH = """
MATCH (p:ResearchPaper)
WHERE p.id > $after
RETURN p.id AS id ORDER BY id LIMIT $limit
"""


def difference(expected_tags, expected_claims, actual):
    if actual is None:
        return "missing_projection"
    if Counter(expected_tags) != Counter(tuple(row) for row in actual["tags"]):
        return "tag_mismatch"
    detailed = any("subject_entity_id" in claim for claim in expected_claims)
    expected = set()
    for claim in expected_claims:
        value = (claim["id"], claim["chunk_id"], claim.get("subject_key", claim["subject"]),
                 claim.get("object_key", claim["baseline"]), claim["predicate"])
        if detailed:
            value += (claim["subject_entity_id"], claim["object_entity_id"],
                      tuple(sorted(claim["subject_aliases"])), tuple(sorted(claim["object_aliases"])))
        expected.add(value)
    actual_claims = [
        (*row[:7], tuple(row[7] or []), tuple(row[8] or [])) if detailed and len(row) == 9 else tuple(row[:5])
        for row in actual["claims"]
    ]
    if len(actual_claims) != len(expected) or set(actual_claims) != expected:
        return "claim_mismatch"
    return None


async def _find_drift(session, graph, after, limit, generation):
    papers = list(await session.scalars(select(Paper).where(
        Paper.status.in_(SEARCHABLE_STATUSES), Paper.paper_id > after,
    ).order_by(Paper.paper_id).limit(limit)))
    ids = [paper.paper_id for paper in papers]
    actual = {row["id"]: row for row in await _read_candidates(
        graph, READ_PROJECTIONS, generation=generation, query_timeout=10, ids=ids,
    )} if ids else {}
    repairs = {}
    for paper in papers:
        row = actual.get(paper.paper_id)
        claims = await projection_claims(session, paper) if row is not None else []
        reason = difference(tags(paper), claims, row)
        if reason:
            repairs[paper.paper_id] = reason
    return ids, repairs


async def _find_orphans(session, graph, after, limit, generation):
    rows = await _read_candidates(graph, SCAN_GRAPH, generation=generation, query_timeout=10, after=after, limit=limit)
    ids = [row["id"] for row in rows]
    existing = set(await session.scalars(select(Paper.paper_id).where(Paper.paper_id.in_(ids)))) if ids else set()
    return ids, {paper_id: "missing_source" for paper_id in ids if paper_id not in existing}


async def reconcile(side, after, limit, apply=False, *, generation=None):
    if apply and not settings.graph_projection_enabled:
        raise ValueError("Graph projection must be enabled to queue repairs")
    async with driver() as graph, session_scope() as session:
        release = await session.get(GraphRelease, 1) if apply or generation is None else None
        if generation is None:
            generation = release.active_generation if release else settings.graph_read_generation
        generation = validate_generation(generation)
        if apply and generation not in write_generations(release):
            raise ValueError("repair generation must match a current Worker write generation")
        scan = _find_drift if side == "postgres" else _find_orphans
        ids, repairs = await scan(session, graph, after, limit, generation)
        if apply:
            for paper_id in repairs:
                await enqueue_projection(session, paper_id)
    return {
        "side": side, "generation": generation, "scanned": len(ids), "repairs": repairs, "applied": apply,
        "next_cursor": ids[-1] if len(ids) == limit else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--side", choices=("postgres", "neo4j"), required=True)
    parser.add_argument("--after", default="")
    parser.add_argument("--limit", type=int, choices=range(1, 101), metavar="1..100", default=50)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--generation")
    args = parser.parse_args()
    if args.apply and not settings.graph_projection_enabled:
        parser.error("--apply requires graph projection enabled")
    try:
        result = asyncio.run(reconcile(args.side, args.after, args.limit, args.apply, generation=args.generation))
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
