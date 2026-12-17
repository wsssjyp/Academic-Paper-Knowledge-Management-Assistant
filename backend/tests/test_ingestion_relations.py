"""Duplicate extracted edges, retry safety and paper provenance."""
import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.orm import APP_SCHEMA, Base, Paper, PaperRelation
from app.models.paper import TagSet
from app.repositories.paper import PaperRepository


def duplicate_tags():
    return TagSet(directions=["Retrieval", "Retrieval"], proposed_methods=["DPR", "DPR"],
                  compared_methods=["BM25", "BM25"], method_improvements=[
                      {"improved_method": "DPR", "baseline_method": "BM25", "description": desc}
                      for desc in ["better top-5", "better top-20", "better top-5"]])


@pytest.mark.asyncio
async def test_extracted_duplicate_edges_are_grouped_and_conflicts_are_atomic():
    session = SimpleNamespace(execute=AsyncMock(), merge=AsyncMock(), flush=AsyncMock())
    await PaperRepository().replace_relations(session, SimpleNamespace(paper_id="p1"), duplicate_tags())
    inserts = [call.args[0] for call in session.execute.await_args_list
               if call.args[0].is_insert and call.args[0].table.name == "paper_relations"]
    assert len(inserts) == 4
    for statement in inserts:
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert "ON CONFLICT ON CONSTRAINT uq_paper_relations_edge" in sql
    improvement = inserts[-1].compile(dialect=postgresql.dialect())
    assert improvement.params["metadata"] == {
        "description": "better top-5", "sources": {"p1": ["better top-5", "better top-20"]}}
    assert "DO UPDATE" in str(improvement)
    assert "jsonb_build_object" in str(improvement)


@pytest.mark.asyncio
@pytest.mark.skipif(not os.environ.get("TEST_INGESTION_POSTGRES_URL"),
                    reason="Dedicated disposable Postgres DSN not configured")
async def test_postgres_duplicate_retry_cross_paper_and_concurrent_provenance():
    # Only the explicitly supplied test DB is used; all data is in a random schema.
    schema = "ingestion_test_" + uuid4().hex
    engine = create_async_engine(os.environ["TEST_INGESTION_POSTGRES_URL"],
                                 execution_options={"schema_translate_map": {APP_SCHEMA: schema}})
    factory = async_sessionmaker(engine, expire_on_commit=False)
    repository = PaperRepository()
    try:
        async with engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            await connection.run_sync(lambda conn: Base.metadata.create_all(conn, tables=[Paper.__table__, PaperRelation.__table__]))
            # Endpoint names are graph identities, not foreign keys.
            from app.models.orm import Direction, Method
            await connection.run_sync(lambda conn: Base.metadata.create_all(conn, tables=[Direction.__table__, Method.__table__]))
        async with factory.begin() as session:
            session.add_all([Paper(paper_id=f"p{i}", title="Fixture", filename="fixture.pdf",
                                  dedup_key=f"p{i}", file_hash=f"p{i}") for i in range(4)])
        async def write(paper_id):
            async with factory.begin() as session:
                tags = duplicate_tags()
                if paper_id != "p0":
                    # Race the first insert of an entirely new shared method too.
                    tags.method_improvements.append({"improved_method": "New method",
                                                     "baseline_method": "BM25", "description": "new evidence"})
                await repository.replace_relations(session, await session.get(Paper, paper_id), tags)
        await write("p0")
        async with factory.begin() as session:
            edge = await session.scalar(select(PaperRelation).where(PaperRelation.relation_type == "IMPROVES_ON"))
            edge.metadata_json = {"description": "legacy evidence", "custom": "keep"}
        await write("p0")  # Same-paper retry must not duplicate an edge or description.
        await asyncio.gather(write("p1"), write("p2"), write("p3"))
        async with factory() as session:
            edges = (await session.scalars(select(PaperRelation))).all()
            assert len(edges) == 14  # Three paper-specific edges per paper, two shared edges.
            edge = next(row for row in edges if row.relation_type == "IMPROVES_ON" and row.source_id == "DPR")
            assert edge.metadata_json["description"] == "legacy evidence"
            assert edge.metadata_json["custom"] == "keep"
            assert edge.metadata_json["sources"] == {
                f"p{i}": ["better top-5", "better top-20"] for i in range(4)}
            new_edge = next(row for row in edges if row.source_id == "New method")
            assert new_edge.metadata_json["sources"] == {f"p{i}": ["new evidence"] for i in range(1, 4)}
    finally:
        async with engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await engine.dispose()
