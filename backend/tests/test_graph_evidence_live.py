"""Opt-in source-bound relation/experiment acceptance on disposable services."""

import asyncio
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.agent.mcp.client import MCPClientManager
from app.agent.state.definitions import RunEvent
from app.agent.state.lifecycle import transition_run
from app.agent.tools.capabilities import ToolContext, ToolRegistry
from app.config import settings
from app.db import close_db, session_scope
from app.maintenance.graph_reconcile import reconcile
from app.mcp_tools.arguments import ChunkSearchArgs, GraphQueryArgs
from app.models.orm import PaperChunk, Thread, User
from app.models.paper import ExperimentRecord, ParsedPaper, TagSet
from app.models.research import ExperimentEvidence, ResearchRelation, SourceSpan
from app.repositories.conversation import conversation_repository
from app.repositories.paper import paper_repository
from app.services.graph_retrieval import expand_chunks
from app.services.graph_sync import handle_projection, record_paper_change
from app.services.research_records import bind_span
from app.services.task_dispatch import GRAPH, broker, consume
from app.services.vector_store import vector_store
from test_graph_acceptance_live import wait_for_projection
from test_mcp_protocol import running_server

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.skipif(
    os.getenv("PHASE27_LIVE") != "1", reason="Disposable services required",
)]


def typed_paper(key, method, target, score):
    definition = "Novel Image Language Encoder (NILE) is an image model."
    assertion = f"{method} is based on {target} for classification."
    texts = [f"{definition} {assertion}",
             f"Table 1: {method} reports {score} points.",
             "Table 1 reports F1 on BenchX version 1.0 for classification.",
             "Table 1 uses the validation split with five seeds and backbone Transformer, no extra training data, at 224x224."]
    chunks = [SimpleNamespace(paper_id=key, chunk_index=i, content=value, metadata_json={})
              for i, value in enumerate(texts)]
    alias = bind_span(SourceSpan(quote=definition, chunk_index=0), chunks, key)
    def entity(name):
        if name == "NILE":
            return dict(name="Novel Image Language Encoder", mention="NILE", aliases=["NILE"],
                        alias_evidence=alias.model_dump())
        return dict(name=name, mention=name)
    relation = ResearchRelation.model_validate(dict(
        predicate="BASED_ON", subject=entity(method), object=entity(target),
        evidence=bind_span(SourceSpan(quote=assertion, chunk_index=0), chunks, key).model_dump(),
    ))
    spans = [ExperimentEvidence(quote=texts[i], chunk_index=i, fields=fields)
             for i, fields in ((1, ["method", "value", "unit"]),
                               (2, ["dataset", "metric", "dataset_version", "task"]),
                               (3, ["split", "protocol", "backbone", "extra_training_data", "input_resolution"]))]
    experiment = ExperimentRecord(method=method, dataset="BenchX", metric="F1", value=score, unit="points",
                                  task="classification", dataset_version="1.0", split="validation", protocol="five seeds",
                                  backbone="Transformer", extra_training_data="no extra training data", input_resolution="224x224",
                                  scope="Table 1", evidence_quote=texts[1],
                                  evidence=[bind_span(span, chunks, key) for span in spans])
    return ParsedPaper(paper_id=key, title=method, filename=f"{key}.pdf", dedup_key=key, file_hash=key,
                       chunks=texts, chunk_metadata=[{"chunk_id": f"{key}:{i}", "page_start": i+1, "page_end": i+1}
                                                     for i in range(len(texts))],
                       tags=TagSet(proposed_methods=[method], datasets=["BenchX"],
                                   research_relations=[relation], experiments=[experiment]))


async def test_source_bound_alias_paths_multispan_comparison_and_withdrawal(monkeypatch, tmp_path):
    assert settings.postgres_url.endswith("/phase27_test")
    assert settings.qdrant_collection == "phase27_acceptance"
    assert settings.neo4j_password == "phase27-local"
    monkeypatch.setattr(settings, "graph_rag_mode", "on")
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    owner, thread = f"r2-owner-{uuid4().hex[:16]}", f"r2-thread-{uuid4().hex[:16]}"
    async def embeddings(texts):
        return [[1.0, 0.0, 0.0] for _ in texts]
    monkeypatch.setattr(vector_store, "_embed_texts", embeddings)
    stop = asyncio.Event()
    worker = asyncio.create_task(consume(GRAPH.kind, handle_projection, stop_event=stop, route=GRAPH))
    try:
        papers = [typed_paper("r2-a", "NextModel", "NILE", "92"),
                  typed_paper("r2-b", "NILE", "Transformer", "90")]
        async with session_scope() as session:
            for paper in papers:
                await paper_repository.upsert_paper(session, paper)
                await paper_repository.replace_chunks(session, paper)
                await record_paper_change(session, paper.paper_id)
        for paper in papers:
            async with session_scope() as session:
                await vector_store.index_paper(session, paper)
        await wait_for_projection()
        async with session_scope() as session:
            session.add(User(id=owner))
            await session.flush()
            session.add(Thread(id=thread, user_id=owner))
            await session.flush()
            run = await conversation_repository.create_run(session, thread_id=thread, user_id=owner, goal="NextModel 的方法基础与实验条件")
        async with session_scope() as session:
            await transition_run(session, run.id, RunEvent.CLAIM)
        generation = run.input_json["research_graph_generation"]
        async with session_scope() as session:
            chunks, coverage = await expand_chunks(session, [], 8, query="NextModel 基于什么方法？", generation=generation)
        assert coverage["status"] == "ready"
        assert coverage["paths"] and len({item["paper_id"] for item in chunks}) == 2
        assert coverage["paths"][0]["implies_transitive_superiority"] is False
        async with running_server(monkeypatch) as url:
            registry = ToolRegistry()
            await MCPClientManager(url).load(registry)
            def context(call):
                return ToolContext(run_id=run.id, user_id=owner, thread_id=thread, tool_call_id=call,
                                   allowed_tools=["search_chunks", "postgres_graph_query"])
            result = await registry.get("postgres_graph_query").handler(
                GraphQueryArgs(paper_id="r2-a", compare_experiments=True), context("typed-comparison"))
            lineage = result["graph"]["method_lineage"]
            assert lineage["paths"][0]["predicates"] == ["BASED_ON", "BASED_ON"]
            pair = result["graph"]["experiment_comparison"]["comparisons"][0]
            assert pair["status"] == "matching_reported_conditions"
            assert pair["left"]["field_evidence"]["dataset"][0]["chunk_id"] == "r2-a:2"
            ids = {item["id"] for item in result["evidence"]}
            assert {"r2-a:1", "r2-a:2", "r2-a:3", "r2-b:1", "r2-b:2", "r2-b:3"} <= ids
            retrieved = await registry.get("search_chunks").handler(
                ChunkSearchArgs(query="NextModel 基于什么方法？", k=8), context("typed-search"))
            assert retrieved["graph_retrieval"]["claims"]
            async with session_scope() as session:
                chunk = await session.get(PaperChunk, "r2-a:0")
                chunk.content += " This source revision changed."
            stale = await registry.get("postgres_graph_query").handler(
                GraphQueryArgs(paper_id="r2-a"), context("changed-source"))
            assert stale["graph"]["method_lineage"]["claims"] == []
            async with session_scope() as session:
                assert await paper_repository.delete(session, "r2-a")
                await record_paper_change(session, "r2-a")
            # Before graph synchronization, PostgreSQL must already hide it.
            withdrawn = await registry.get("postgres_graph_query").handler(
                GraphQueryArgs(paper_id="r2-a"), context("withdrawn-source"))
            assert not withdrawn["graph"].get("paper")
        await wait_for_projection()
        for side in ("postgres", "neo4j"):
            assert not (await reconcile(side, "", 20, generation=generation))["repairs"]
    finally:
        stop.set()
        await asyncio.wait_for(worker, 10)
        await broker.close()
        await close_db()
