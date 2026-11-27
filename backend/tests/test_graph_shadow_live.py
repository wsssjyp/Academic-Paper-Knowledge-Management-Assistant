"""Opt-in shadow trial using real paper text, Embedding, and HTTP MCP."""

import asyncio
import json
import logging
import os
from pathlib import Path
from time import monotonic

import pytest

from app.agent.mcp.client import MCPClientManager
from app.agent.state.definitions import RunEvent
from app.agent.state.lifecycle import initialize_run, transition_run
from app.agent.tools.capabilities import ToolContext, ToolRegistry
from app.config import settings
from app.db import close_db, session_scope
from app.maintenance.graph_projection import rebuild
from app.mcp_tools.arguments import ChunkSearchArgs
from app.models.orm import Run, Thread, User
from app.models.paper import TagSet
from app.models.workspace import WorkspaceProject
from app.repositories.paper import paper_repository
from app.services.vector_store import vector_store
from scripts.phase27_quality_pilot import SOURCES, load_paper
from test_mcp_protocol import running_server

pytestmark = [pytest.mark.asyncio, pytest.mark.integration, pytest.mark.skipif(
    os.environ.get("PHASE27_SHADOW_LIVE") != "1", reason="Disposable real services required",
)]
QUESTIONS = (
    "CLIP-RC 的区域级桥接如何处理区域识别？",
    "CLIP-RC 的 PASCAL VOC 2012 结果采用了哪些指标？",
    "综述中的 MaskCLIP 如何将 CLIP 用于语义分割？",
    "比较 CLIP 区域线索方法与训练免除分割的研究对象。",
)


async def build_corpus():
    root = Path(__file__).resolve().parents[2]
    for key in ("regional", "survey"):
        paper, _ = load_paper(root, key, *SOURCES[key])
        # Seed the explicitly shared topic. The pilot evaluated live extraction
        # separately; this trial isolates serving and project scope.
        paper.tags = TagSet(directions=["semantic segmentation", "CLIP"])
        async with session_scope() as session:
            await paper_repository.upsert_paper(session, paper)
            await paper_repository.replace_chunks(session, paper)
        async with session_scope() as session:
            await vector_store.index_paper(session, paper)
    await rebuild("", 2, True, generation="legacy")


async def create_trial_runs():
    async with session_scope() as session:
        session.add(User(id="shadow-reviewer"))
        await session.flush()
        for cohort in ("trial", "control"):
            project = WorkspaceProject(id=f"project-{cohort}", user_id="shadow-reviewer", name=cohort)
            session.add(project)
            await session.flush()
            thread = Thread(id=f"thread-{cohort}", project_id=project.id,
                            user_id="shadow-reviewer", next_run_sequence=2)
            session.add(thread)
            await session.flush()
            run = Run(id=f"run-{cohort}", thread_id=thread.id, user_id="shadow-reviewer",
                      queue_sequence=1, mode="normal", input_json={
                          "goal": "Literature search", "project_id": project.id,
                          "research_graph_generation": "legacy", "research_options": {"retrieval_top_k": 2},
                      }, state_json={})
            session.add(run)
            await initialize_run(session, thread, run)
            await transition_run(session, run.id, RunEvent.CLAIM)


async def search(url, cohort, phase):
    registry = ToolRegistry()
    await MCPClientManager(url).load(registry)
    tool = registry.get("search_chunks")
    results = []
    for index, query in enumerate(QUESTIONS):
        start = monotonic()
        data = await tool.handler(
            ChunkSearchArgs(query=query, k=2), ToolContext(
                run_id=f"run-{cohort}", user_id="shadow-reviewer",
                thread_id=f"thread-{cohort}", tool_call_id=f"{phase}-{cohort}-{index}",
                allowed_tools=["search_chunks"],
            ),
        )
        assert data.get("graph_retrieval") is None
        assert data["chunks"] and data["evidence"]
        results.append({
            "question": index + 1,
            "chunk_ids": [row["chunk_id"] for row in data["chunks"]],
            "evidence_ids": [row["id"] for row in data["evidence"]],
            "elapsed_ms": round((monotonic() - start) * 1000),
        })
    return results


def audit_events(caplog):
    return [record.getMessage() for record in caplog.records
            if record.name == "app.services.graph_shadow" and record.getMessage().startswith("graph_shadow generation=")]


async def test_controlled_shadow_trial_and_disable(monkeypatch, caplog):
    assert settings.postgres_url.endswith("/phase27_test")
    assert settings.qdrant_collection == "phase27_shadow"
    assert settings.neo4j_password == "phase27-local"
    assert settings.resolved_embedding_api_key
    monkeypatch.setattr(settings, "graph_rag_mode", "shadow")
    monkeypatch.setattr(settings, "graph_shadow_sample_rate", 1)
    monkeypatch.setattr(settings, "graph_shadow_project_ids", ["project-trial"])
    caplog.set_level(logging.INFO, logger="app.services.graph_shadow")

    try:
        await build_corpus()
        await create_trial_runs()
        async with running_server(monkeypatch) as url:
            control = await search(url, "control", "shadow")
            assert audit_events(caplog) == []
            trial = await search(url, "trial", "shadow")
            async with asyncio.timeout(15):
                while len(audit_events(caplog)) < len(QUESTIONS):
                    await asyncio.sleep(0.05)
            events = audit_events(caplog)
            assert len(events) == len(QUESTIONS)
            assert all("status=ready" in event for event in events)
        monkeypatch.setattr(settings, "graph_rag_mode", "off")
        async with running_server(monkeypatch) as url:
            disabled = await search(url, "trial", "off")
            assert audit_events(caplog) == events
        def visible(rows):
            return [(row["chunk_ids"], row["evidence_ids"]) for row in rows]
        assert visible(trial) == visible(control) == visible(disabled)
        Path(os.environ["PHASE27_SHADOW_REPORT"]).write_text(json.dumps({
            "papers": list(SOURCES)[:2],
            "embedding_model": settings.embedding_model,
            "trial_project": trial, "excluded_project": control,
            "after_disabling": disabled, "shadow_metrics": events,
            "same_visible_evidence": True,
        }, indent=2), encoding="utf-8")
    finally:
        await close_db()
