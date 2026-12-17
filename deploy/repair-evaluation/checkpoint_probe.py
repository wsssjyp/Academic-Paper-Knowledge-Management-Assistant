"""Read only evaluation Run/checkpoint diagnostics; no private provider data."""
import asyncio
import json
from pathlib import Path
import sys


async def main():
    from app.config import settings
    assert "repair_acceptance" in settings.postgres_url
    from app.db import session_scope, close_db
    from app.models.orm import Run
    from app.agent.resources import agent_resources
    await agent_resources.initialize()
    result = []
    for identifier in sys.argv[1:]:
        async with session_scope() as session:
            run = await session.get(Run, identifier)
        assert run is not None
        saved = await agent_resources.checkpointer.aget_tuple({"configurable": {
            "thread_id": run.thread_id, "checkpoint_ns": "", "graph_version": "agent-state-v1"}})
        state = saved.checkpoint.get("channel_values", {}) if saved else {}
        result.append({"run_id": identifier, "run_status": run.status, "error": run.error,
            "checkpoint_matches_run": state.get("control", {}).get("run_id") == identifier,
            "budget_state": state.get("budget_state"), "context_state": state.get("context_state"),
            "intent_usage": state.get("intent_state", {}).get("usage"),
            "intent_revision": state.get("intent_state", {}).get("revision"),
            "validation": state.get("validation"), "subagents": state.get("subagents", []),
            "collaboration_outcome": state.get("collaboration_outcome") or state.get("control", {}).get("collaboration_outcome"),
            "receipts": [{"tool_name": x.get("tool_name"), "status": x.get("status"),
                "error": x.get("error"), "evidence_ids": x.get("evidence_ids")} for x in state.get("receipts", [])]})
    print(json.dumps(result, ensure_ascii=False, default=str))
    await agent_resources.close()
    await close_db()


asyncio.run(main())
