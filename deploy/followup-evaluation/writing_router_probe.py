"""Read-only real-model Router replay; no database, sandbox or application runs."""
import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))


async def main():
    from langchain_core.messages import HumanMessage
    from app.agent.governance import Governance
    from app.agent.intent.router import recognize
    from app.config import settings

    target = ROOT / "docs/testing/writing-router-fix-2026-11-03-live.json"
    with target.open("x", encoding="utf-8") as handle:
        json.dump({"status": "running"}, handle)
    old = json.loads((ROOT / "docs/testing/minimal-retest-2026-11-03/writing.json").read_text(encoding="utf-8"))["writing_run"]
    source = old["input"]
    governance = Governance()
    runtime = SimpleNamespace(intent_model=None, _governance=lambda _: governance,
                              _budget_snapshot=lambda _: {})
    run_id = "writing-router-fix-readonly"
    control = {key: source[key] for key in ("task_type", "target_path", "target_range", "project_id", "research_options")}
    control["run_id"] = run_id
    state = {"control": control, "context_input": [HumanMessage(id=old["user_message_id"],
        content=source["goal"], additional_kwargs={"run_id": run_id})],
        "intent_state": source["intent_router"], "evidence": []}
    result = (await recognize(runtime, state))["intent_state"]
    decision = result.get("decision") or {}
    tasks = decision.get("tasks", [])
    checks = {
        "recognized": result["status"] == "recognized",
        "writer_required": "writer" in result.get("required_roles", []),
        "no_clarification": not decision.get("needs_clarification", True),
        "range_preserved": any(task.get("slots", {}).get("target_path") == source["target_path"]
            and task.get("slots", {}).get("target_range") == source["target_range"] for task in tasks),
        "restrictions_preserved": {"search", "compile"} <= set(decision.get("constraints", {}).get("forbidden_actions", [])),
    }
    report = {"scope": "original writing goal and scope, real Router model only; no application execution",
        "model": settings.chat_model, "prompt_version": result["prompt_version"],
        "status": "passed" if all(checks.values()) else "not_passed", "checks": checks,
        "attempts": result["attempts"], "error": result.get("error"),
        "validation_failures": result["validation_failures"], "usage": result["usage"],
        "tasks": [{"intent": task["intent"], "target_range": task.get("slots", {}).get("target_range")} for task in tasks],
        "money_cost": None}
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


asyncio.run(main())
