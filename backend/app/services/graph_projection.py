"""Neo4j writes for the shared paper projection."""

from sqlalchemy import select

from app.config import settings
from app.db import session_scope
from app.models.orm import GraphRelease, Paper, PaperChunk
from app.services.graph_generation import generation_query, write_generations
from app.services.graph_lineage import verified_claims
from app.services.graph_retrieval import SEARCHABLE_STATUSES, tags

REPLACE = """
MERGE (p:ResearchPaper {id: $paper_id})
WITH p
OPTIONAL MATCH (p)-[edge:RESEARCH_TAG]->(:ResearchTag)
DELETE edge
WITH DISTINCT p
UNWIND $tags AS item
MERGE (t:ResearchTag {kind: item.kind, name: item.name})
MERGE (p)-[:RESEARCH_TAG]->(t)
"""

REPLACE_CLAIMS = """
MATCH (p:ResearchPaper {id: $paper_id})
CALL (p) {
    MATCH (p)<-[:FROM_PAPER]-(e:ResearchEvidence)
    OPTIONAL MATCH (e)<-[:SUPPORTED_BY]-(c:ResearchClaim)
    DETACH DELETE c, e
}
WITH p
UNWIND $claims AS item
MERGE (subject:ResearchTag {kind: 'method', name: item.subject_key})
MERGE (baseline:ResearchTag {kind: 'method', name: item.object_key})
SET subject.entity_id = item.subject_entity_id, baseline.entity_id = item.object_entity_id
// Aliases stay on the source claim, so withdrawing one source withdraws its aliases.
CREATE (c:ResearchClaim {id: item.id, predicate: item.predicate})
SET c.subject_aliases = item.subject_aliases, c.object_aliases = item.object_aliases
CREATE (e:ResearchEvidence {id: item.id, chunk_id: item.chunk_id})
CREATE (c)-[:SUBJECT]->(subject)
CREATE (c)-[:OBJECT]->(baseline)
CREATE (c)-[:SUPPORTED_BY]->(e)-[:FROM_PAPER]->(p)
FOREACH (alias IN item.subject_aliases |
    MERGE (a:ResearchTag {kind: 'method_alias', name: alias})
    MERGE (c)-[:ALIAS_SUBJECT]->(a)
)
FOREACH (alias IN item.object_aliases |
    MERGE (a:ResearchTag {kind: 'method_alias', name: alias})
    MERGE (c)-[:ALIAS_OBJECT]->(a)
)
"""


DELETE_PAPER = """
MATCH (p:ResearchPaper {id: $paper_id})
CALL (p) {
    MATCH (p)<-[:FROM_PAPER]-(e:ResearchEvidence)
    OPTIONAL MATCH (e)<-[:SUPPORTED_BY]-(c:ResearchClaim)
    DETACH DELETE c, e
}
DETACH DELETE p
"""


async def replace_paper(tx, paper_id, paper_tags, claims, generations):
    for generation in generations:
        if paper_tags is None:
            await (await tx.run(generation_query(DELETE_PAPER, generation), paper_id=paper_id)).consume()
            continue
        await (await tx.run(
            generation_query(REPLACE, generation), paper_id=paper_id, tags=paper_tags,
        )).consume()
        await (await tx.run(
            generation_query(REPLACE_CLAIMS, generation), paper_id=paper_id, claims=claims,
        )).consume()


async def project_current_paper(graph, paper_id, *, generations=None):
    """Call under the shared paper claim used by ingestion and deletion."""
    async with session_scope() as session:
        if generations is None:
            generations = write_generations(await session.get(GraphRelease, 1))
        paper = await session.get(Paper, paper_id)
        if paper is not None and paper.status not in SEARCHABLE_STATUSES:
            return
        claims = await projection_claims(session, paper) if paper is not None else []
    paper_tags = None if paper is None else [
        {"kind": kind, "name": name} for kind, name in sorted(tags(paper))
    ]
    async with graph.session(database=settings.neo4j_database) as session:
        await session.execute_write(
            replace_paper, paper_id, paper_tags, claims,
            generations,
        )


async def projection_claims(session, paper):
    if not (getattr(paper, "research_relations", None) or any(
        isinstance(item, dict) and item.get("evidence_quote") for item in (paper.method_improvements or [])
    )):
        return []
    chunks = list(await session.scalars(
        select(PaperChunk).where(PaperChunk.paper_id == paper.paper_id)
        .order_by(PaperChunk.chunk_index).limit(512)
    ))
    return list(verified_claims(paper, chunks).values())
