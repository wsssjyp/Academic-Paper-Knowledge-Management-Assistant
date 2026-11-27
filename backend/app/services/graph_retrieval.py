"""Neo4j candidate expansion for the shared paper library."""

import asyncio
import logging
import re
from time import monotonic

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.orm import Paper, PaperChunk
from app.repositories.paper import chunk_to_dict
from app.services.graph_generation import generation_query
from app.services.research_records import mentions, normalize

logger = logging.getLogger(__name__)
TAG_FIELDS = {"direction": "directions", "method": "proposed_methods", "dataset": "datasets"}
SEARCHABLE_STATUSES = ("ready", "indexed")

EXPAND = """
UNWIND $seeds AS seed
MATCH (p:ResearchPaper {id: seed})
CALL (p) {
    MATCH (p)-[:RESEARCH_TAG]->(t:ResearchTag)
    RETURN t ORDER BY t.kind, t.name LIMIT 12
}
CALL (p, t) {
    MATCH (t)<-[:RESEARCH_TAG]-(peer:ResearchPaper)
    WHERE peer <> p
    RETURN peer ORDER BY peer.id LIMIT 5
}
RETURN p.id AS seed, peer.id AS peer, t.kind AS kind, t.name AS name
ORDER BY seed, kind, name, peer
LIMIT 60
"""


def tags(paper: Paper) -> set[tuple[str, str]]:
    return {
        (kind, normalize(value))
        for kind, field in TAG_FIELDS.items()
        for value in (getattr(paper, field) or [])
        if isinstance(value, str) and 2 <= len(normalize(value)) <= 200
    }


def driver():
    from neo4j import AsyncGraphDatabase

    return AsyncGraphDatabase.driver(
        settings.neo4j_uri,
        auth=(settings.neo4j_user, settings.neo4j_password),
        connection_timeout=1,
        connection_acquisition_timeout=1,
        max_transaction_retry_time=0,
    )


async def expand_chunks(
    session: AsyncSession, baseline: list[dict], limit: int, *, generation=None, query="", trace=None,
    relation_query=None,
) -> tuple[list[dict], dict]:
    """Rank graph evidence with hybrid hits, preserving the best baseline hit."""
    from app.services.graph_lineage import ENTITY_CLAIMS, NEIGHBORS, _join_paths, _read_candidates, _verify_candidates

    seeds = list(dict.fromkeys(row["paper_id"] for row in baseline))[:4]
    terms = entity_terms(query)
    if relation_query is None:
        relation_query = wants_relations(query)
    if (not seeds and not (relation_query and terms)) or limit < 2:
        return baseline, {"status": "no_seeds"}
    from neo4j import Query, RoutingControl
    from neo4j.exceptions import DriverError, Neo4jError

    started = monotonic()
    try:
        async with asyncio.timeout(1.5), driver() as graph:
            direct_rows = []
            if relation_query and terms:
                direct_rows, _, _ = await graph.execute_query(
                    Query(generation_query(ENTITY_CLAIMS, generation), timeout=1),
                    terms=terms, database_=settings.neo4j_database, routing_=RoutingControl.READ,
                )
            paths, _, _ = await graph.execute_query(
                Query(generation_query(EXPAND, generation), timeout=1),
                seeds=seeds,
                database_=settings.neo4j_database,
                routing_=RoutingControl.READ,
            )
    except (TimeoutError, DriverError, Neo4jError):
        logger.warning("Graph expansion unavailable")
        return baseline, {"status": "graph_unavailable"}

    direct_claims, direct_evidence = await _verify_candidates(session, direct_rows)
    # Recheck the queried alias against the current PostgreSQL assertion. A stale
    # graph alias must not attach a valid but unrelated claim to this question.
    direct_claims = {
        key: claim for key, claim in direct_claims.items()
        if any(row["claim_id"] == key and row.get("matched") in {
            *claim.get("subject_aliases", [claim["subject"]]),
            *claim.get("object_aliases", [claim["baseline"]]),
        } for row in direct_rows)
    }
    direct_ids = {claim["chunk_id"] for claim in direct_claims.values()}
    direct = [row for key, row in direct_evidence.items() if key in direct_ids]
    relation_paths = []
    status = "ready"
    if direct_claims:
        # Independent entity entry supports two-hop paths too. All graph calls
        # share one remaining time budget rather than receiving 1.5s each.
        remaining = 1.5 - (monotonic() - started)
        if remaining <= 0:
            status = "expansion_unavailable"
        else:
            try:
                async with asyncio.timeout(remaining), driver() as graph:
                    neighbors = await _read_candidates(
                        graph, NEIGHBORS, generation=generation, paper_id="",
                        methods=sorted({claim[key] for claim in direct_claims.values()
                                        for key in ("subject_key", "object_key")})[:8],
                        entity_ids=sorted({claim[key] for claim in direct_claims.values()
                                           for key in ("subject_entity_id", "object_entity_id")})[:16],
                    )
            except (TimeoutError, DriverError, Neo4jError):
                status = "expansion_unavailable"
            else:
                neighbor_claims, neighbor_evidence = await _verify_candidates(session, neighbors)
                relation_paths = _join_paths(direct_claims.values(), neighbor_claims.values())
                used = {key for path in relation_paths for key in path["claim_ids"]}
                direct_claims.update({key: claim for key, claim in neighbor_claims.items() if key in used})
                direct_ids = {claim["chunk_id"] for claim in direct_claims.values()}
                direct_evidence.update(neighbor_evidence)
                direct = [row for key, row in direct_evidence.items() if key in direct_ids]
    ids = set(seeds) | {path["peer"] for path in paths}
    papers = {
        paper.paper_id: paper
        for paper in await session.scalars(
            select(Paper).where(Paper.paper_id.in_(ids), Paper.status.in_(SEARCHABLE_STATUSES))
        )
    }
    baseline_by_paper = {}
    for row in baseline:
        baseline_by_paper.setdefault(row["paper_id"], []).append(row)
    current_tags = {key: tags(paper) for key, paper in papers.items()}
    additions = list(direct)
    accepted = []
    seen_peers = set()
    chunks_by_peer = {}
    for path in paths:
        seed, peer, kind, name = (path[key] for key in ("seed", "peer", "kind", "name"))
        tag = (kind, name)
        if peer in seen_peers or tag not in current_tags.get(seed, ()):
            continue
        if tag not in current_tags.get(peer, ()):
            continue
        if not any(mentions(row.get("content", ""), name) for row in baseline_by_paper[seed]):
            continue
        if peer not in chunks_by_peer:
            chunks_by_peer[peer] = list(await session.scalars(
                select(PaperChunk).where(PaperChunk.paper_id == peer)
                .where(PaperChunk.content.ilike("%" + name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%", escape="\\"))
                .order_by(PaperChunk.chunk_index).limit(96)
            ))
        for chunk in sorted(chunks_by_peer[peer], key=lambda item: (-relevance(item.content, query), item.chunk_id)):
            if not mentions(chunk.content, name) or (query and not relevance(chunk.content, query)):
                continue
            additions.append({**chunk_to_dict(chunk), "title": papers[peer].title})
            accepted.append({
                "seed_paper_id": seed, "paper_id": peer, "chunk_id": chunk.chunk_id,
                "shared_tag_type": kind, "shared_tag": name,
            })
            seen_peers.add(peer)
            break
        if len(additions) >= 32:
            break
    # A validated, query-matched assertion precedes a generic shared-tag hit.
    additions.sort(key=lambda row: (row["chunk_id"] not in direct_ids,
                                    -relevance(row.get("content", ""), query), row["chunk_id"]))
    fused = fuse_chunks(baseline, additions, limit)
    if trace is not None:
        trace.update(graph=[row["chunk_id"] for row in additions],
                     fused=[row["chunk_id"] for row in fused])
    selected = {row["chunk_id"] for row in fused}
    claims = {key: claim for key, claim in direct_claims.items() if claim["chunk_id"] in selected}
    selected_paths = [path for path in relation_paths if all(key in claims for key in path["claim_ids"])]
    return fused, {
        "status": status, "shared_tags": [path for path in accepted if path["chunk_id"] in selected],
        "claims": list(claims.values()), "paths": selected_paths,
        "truncated": (len(paths) >= 60 or len(direct_rows) >= 48 or len(claims) < len(direct_claims)
                      or len(selected_paths) < len(relation_paths)
                      or any(len(rows) >= 96 for rows in chunks_by_peer.values())),
    }


def entity_terms(query):
    words = re.findall(r"[a-z0-9][a-z0-9_./+\-]*|[\u4e00-\u9fff]+", normalize(query))[:40]
    return list(dict.fromkeys(
        " ".join(words[start:start + length])
        for length in range(1, 7) for start in range(len(words) - length + 1)
    ))[:240]


def wants_relations(query):
    return bool(re.search(
        r"\b(?:base|based|foundation|backbone|derived|uses?|components?|adapts?|improves?|improvement|evolution|compare|comparison|related|relationship|lineage)\b"
        r"|基于|基础|基座|演进|改进|关系|关联|对比|比较|采用|使用|组件|用于|追溯|改动|派生|依赖|源自", normalize(query),
    ))


def relevance(content, query):
    # A cheap, deterministic within-paper ranker. The shared tag alone does not
    # decide which paragraph of a long paper becomes evidence.
    words = [term for term in entity_terms(query) if " " not in term and len(term) > 2]
    stop = {"the", "what", "which", "does", "with", "from", "and", "how", "are", "was", "for"}
    return sum(mentions(content, term) for term in words if term not in stop)


def fuse_chunks(baseline, graph_rows, limit):
    """RRF with deterministic ties and a soft per-paper quota."""
    records, scores = {}, {}
    for rows in (baseline, graph_rows):
        seen = set()
        for rank, row in enumerate(rows, 1):
            key = row["chunk_id"]
            if key in seen:
                continue
            seen.add(key)
            records.setdefault(key, row)
            scores[key] = scores.get(key, 0) + 1 / (60 + rank)
    baseline_order = {row["chunk_id"]: index for index, row in enumerate(baseline)}
    ranked = sorted(records, key=lambda key: (-scores[key], baseline_order.get(key, len(baseline)), key))
    result, used, counts = [], set(), {}
    # Keep the top hybrid result unless it duplicates an already chosen item.
    if baseline:
        result.append(baseline[0])
        used.add(baseline[0]["chunk_id"])
        counts[baseline[0]["paper_id"]] = 1
    for enforce_quota in (True, False):
        for key in ranked:
            paper_id = records[key]["paper_id"]
            if key in used or (enforce_quota and counts.get(paper_id, 0) >= max(2, limit // 3)):
                continue
            result.append(records[key])
            used.add(key)
            counts[paper_id] = counts.get(paper_id, 0) + 1
            if len(result) >= limit:
                return result[:limit]
    return result[:limit]
