"""Opt-in full main/specialist runtime over the isolated real paper corpus.

Uses application service wiring, real providers, HTTP MCP, SQL persistence and
authenticated API SSE/history. API transport is ASGI; no deployed web UI claim.
"""
import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.agent.resources import agent_resources
from app.agent.service import agent_service
from app.auth import issue_session
from app.config import settings
from app.db import close_db, session_scope
from app.models.orm import User, Run
from app.repositories.conversation import conversation_repository
from app.repositories.events import event_repository
from app.workspaces.service import workspace_service
from test_mcp_protocol import running_server

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.skipif(
    os.getenv("PHASE27_AGENT_LIVE") != "1", reason="Isolated corpus and real providers required")]


@pytest.fixture(scope="session")
def event_loop_policy():
    return asyncio.WindowsSelectorEventLoopPolicy() if os.name == "nt" else asyncio.DefaultEventLoopPolicy()


@pytest.mark.parametrize("question_kind", ["legacy", "crosspaper-comparison", "crosspaper-bridge"])
async def test_real_main_specialist_mcp_checkpoint_and_authenticated_sse(monkeypatch, question_kind):
    assert settings.postgres_url.endswith("/phase27_quality")
    assert settings.qdrant_collection == "phase27_quality"
    assert settings.neo4j_password == "phase27-local"
    monkeypatch.setattr(settings, "context_management_enabled", False)
    monkeypatch.setattr(settings, "checkpoint_cache_enabled", False)
    monkeypatch.setattr(settings, "intent_router_mode", "off")
    monkeypatch.setattr(settings, "model_budget_enabled", False)
    monkeypatch.setattr(settings, "agent_context_char_budget", 120_000)
    monkeypatch.setattr(settings, "allow_anonymous_default_user", False)
    monkeypatch.setattr(settings, "artifact_inline_max_chars", 100_000)
    monkeypatch.setattr(settings, "crosspaper_evidence_enabled", question_kind != "legacy")
    goals = {
        "legacy": ("请在内部论文库查证 MaskCLIP 与 CLIP 的关系。需要原文证据、完整证据 ID，"
                   "明确‘在分割任务中适配’是否等于‘模型性能全面改进’。只做资料核查，回答不超过250字。"),
        "crosspaper-comparison": ("CLIP-RC 和综述讨论的方法都依赖 CLIP，为什么不能把 CLIP-RC 也算成无需额外训练？"
                                  "请同时给出原论文训练设置和综述的定义。"),
        "crosspaper-bridge": ("请分别用 CLIP-RC 原论文和综述构造 CLIP-RC、CLIP、MaskCLIP 的有出处关系路径。"
                              "共享 CLIP 基座能否证明 CLIP-RC 改进自 MaskCLIP？"),
    }
    owner, thread_id = f"r3-{uuid4().hex[:16]}", f"r3-{uuid4().hex[:16]}"
    report = {"profile": "isolated-quality", "model": settings.chat_model,
              "api_transport": "ASGI", "main_specialist_policy": True,
              "context_management": False, "intent_router": "off", "status": "started", "question_kind": question_kind}
    run_id = None
    pump = None
    try:
        async with running_server(monkeypatch) as url:
            monkeypatch.setattr(settings, "mcp_internal_url", url)
            await agent_service.initialize()
            assert agent_resources.backend == "postgres"
            agent_service.runtime.model.max_retries = 0
            agent_service.runtime.model.max_tokens = 4096
            # Deployment workers normally drive tick; the fixture starts only
            # this scheduler, avoiding ingestion or unrelated maintenance jobs.
            async def tick_subtasks():
                while True:
                    await agent_service.subtask_scheduler.tick()
                    await asyncio.sleep(.2)
            pump = asyncio.create_task(tick_subtasks())
            async with session_scope() as session:
                session.add(User(id=owner))
            project = await workspace_service.create_project(owner, "Phase27 citation acceptance")
            async with session_scope() as session:
                thread = await conversation_repository.create_thread(session, user_id=owner,
                    project_id=project["id"], title="GraphRAG live")
                thread_id = thread.id
                token = await issue_session(session, user_id=owner)
                run = await conversation_repository.create_run(session, thread_id=thread_id, user_id=owner,
                    goal=goals[question_kind],
                    input_scope={"research_options": {"allow_external_search": False, "retrieval_top_k": 4,
                        "selected_paper_ids": ["survey", "regional"], "selected_material_ids": []}})
                run_id = run.id
            from app.api.runs import router as runs_router
            from app.api.threads import router as threads_router
            app = FastAPI()
            app.include_router(runs_router)
            app.include_router(threads_router)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://acceptance",
                    cookies={settings.auth_cookie_name: token}, timeout=600) as client:
                execution = asyncio.create_task(agent_service.run_manager.execute(run_id))
                stream = await asyncio.wait_for(client.get(f"/api/v2/runs/{run_id}/events/stream"), 600)
                result = await asyncio.wait_for(execution, 10)
                report["sse_status"] = stream.status_code
                report["sse_types"] = [line[7:] for line in stream.text.splitlines() if line.startswith("event: ")]
                async with session_scope() as session:
                    stored = await session.get(Run, run_id)
                    report.update(run_status=stored.status, error=stored.error, answer=stored.output_json)
                    events = await event_repository.list_after(session, run_id, limit=1000)
                report["tool_names"] = [e.payload.get("tool_name") or e.payload.get("name") for e in events if e.type == "tool.finished"]
                children = await agent_service.subtask_scheduler.list(run_id)
                report["children"] = [{key: c.get(key) for key in ("role", "status", "review")} for c in children]
                assert stream.status_code == 200
                assert report["run_status"] == "completed", report.get("error")
                assert "run.terminal" in report["sse_types"]
                assert result["validation"]["valid"] and result["final_answer"]["citations"]
                assert any(c["status"] == "completed" and c.get("review", {}).get("status") == "accepted" for c in children)
                if question_kind != "legacy":
                    collected = [e.payload for e in events if e.type == "subtask.research.evidence_collected"]
                    report["collections"] = collected
                    assert collected and all(row["additional_rounds"] <= 2 for row in collected)
                    citations = result["final_answer"]["citations"]
                    assert {row["paper_id"] for row in citations if row.get("source_type") == "crosspaper_evidence"} >= {
                        "regional", "survey"}
                    if question_kind == "crosspaper-comparison":
                        assert {"regional:p05", "survey:p02"} <= {row["evidence_id"] for row in citations}
                # Close/reopen SQL checkpoint resources and reconstruct the service.
                before = len(events)
                pump.cancel()
                await asyncio.gather(pump, return_exceptions=True)
                pump = None
                await agent_service.close()
                await agent_service.initialize()
                history = await client.get(f"/api/v2/threads/{thread_id}/messages")
                report["history_status"] = history.status_code
                report["history"] = history.json()
                assert history.status_code == 200
                assert any(m.get("answer", {}).get("citations") for m in history.json()["messages"])
                replay = await agent_service.run_manager.execute(run_id)
                async with session_scope() as session:
                    after = await event_repository.list_after(session, run_id, limit=1000)
                assert len(after) == before
                report["duplicate_delivery_no_reexecution"] = True
                cursor = events[len(events)//2].seq
                resumed = await client.get(f"/api/v2/runs/{run_id}/events/stream", headers={"Last-Event-ID": str(cursor)})
                resumed_ids = [int(line[4:]) for line in resumed.text.splitlines() if line.startswith("id: ")]
                assert resumed_ids == [e.seq for e in events if e.seq > cursor]
                report["sse_resume_exact"] = True
            report["status"] = "passed"
    finally:
        if pump:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
        report["run_id"] = run_id
        if run_id and report["status"] != "passed":
            async with session_scope() as session:
                stored = await session.get(Run, run_id)
                events = await event_repository.list_after(session, run_id, limit=1000)
            report.update(status="failed", run_status=stored.status, error=stored.error, answer=stored.output_json,
                          collections=[e.payload for e in events if e.type == "subtask.research.evidence_collected"])
        path = os.getenv("PHASE27_AGENT_REPORT")
        if path:
            Path(path.format(question_kind=question_kind)).write_text(
                json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        await agent_service.close()
        await close_db()
