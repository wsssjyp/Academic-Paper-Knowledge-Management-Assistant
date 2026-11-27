"""Build or refresh the Neo4j shared paper tag projection."""

import argparse
import asyncio

from sqlalchemy import select

from app.config import settings
from app.db import session_scope
from app.models.orm import Paper
from app.services.graph_generation import active_generation, generation_query, validate_generation
from app.services.graph_projection import project_current_paper
from app.services.graph_retrieval import SEARCHABLE_STATUSES, driver
from app.services.ingestion_claim import paper_claim

async def rebuild(after: str, limit: int, apply: bool, *, generation: str | None = None) -> None:
    async with session_scope() as session:
        generation = validate_generation(await active_generation(session) if generation is None else generation)
        papers = list(await session.scalars(
            select(Paper).where(Paper.paper_id > after, Paper.status.in_(SEARCHABLE_STATUSES))
            .order_by(Paper.paper_id).limit(limit)
        ))
    print(f"generation={generation} papers={len(papers)}")
    if apply:
        async with driver() as graph:
            for ddl in (
                "CREATE CONSTRAINT research_paper_id IF NOT EXISTS "
                "FOR (p:ResearchPaper) REQUIRE p.id IS UNIQUE",
                "CREATE CONSTRAINT research_tag_key IF NOT EXISTS "
                "FOR (t:ResearchTag) REQUIRE (t.kind, t.name) IS UNIQUE",
            ):
                await graph.execute_query(generation_query(ddl, generation), database_=settings.neo4j_database)
            for paper in papers:
                async with paper_claim(paper.paper_id):
                    await project_current_paper(graph, paper.paper_id, generations=(generation,))
    if papers:
        print(f"next_cursor={papers[-1].paper_id}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--after", default="")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--generation")
    args = parser.parse_args()
    if not 1 <= args.limit <= 1000:
        parser.error("--limit must be between 1 and 1000")
    if args.generation is not None:
        try:
            validate_generation(args.generation)
        except ValueError as exc:
            parser.error(str(exc))
    asyncio.run(rebuild(args.after, args.limit, args.apply, generation=args.generation))


if __name__ == "__main__":
    main()
