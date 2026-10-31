"""Small real HTTP/model/MCP smoke probe; only disposable synthetic user data."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

import httpx

BASE = "http://127.0.0.1:28480"
REPORT = Path(__file__).resolve().parents[2] / "docs/testing/recent-features-smoke-2026-10-31.json"
report = {"date": "2026-10-31", "base_url": BASE, "checks": [], "runs": []}
client = httpx.Client(base_url=BASE, timeout=45, trust_env=False)


def save():
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def request(method, path, **kwargs):
    response = client.request(method, path, **kwargs)
    if response.status_code >= 400:
        raise RuntimeError(f"{method} {path}: {response.status_code} {response.text[:600]}")
    return response.json()


def check(name, condition, **details):
    report["checks"].append({"name": name, "passed": bool(condition), **details})
    save()
    print(json.dumps(report["checks"][-1], ensure_ascii=False), flush=True)


def run(thread, goal, options=None, timeout=240):
    started = time.monotonic()
    payload = {"goal": goal, "idempotency_key": str(uuid4()), "research_options": options or {}}
    row = request("POST", f"/api/v2/threads/{thread}/runs", json=payload)
    duplicate = request("POST", f"/api/v2/threads/{thread}/runs", json=payload)
    check("run_idempotency", duplicate["id"] == row["id"], run_id=row["id"])
    deadline = time.monotonic() + timeout
    while row["status"] in {"queued", "running"} and time.monotonic() < deadline:
        time.sleep(2)
        row = request("GET", f"/api/v2/runs/{row['id']}")
    if row["status"] in {"queued", "running"}:
        request("POST", f"/api/v2/runs/{row['id']}/cancel")
    events = request("GET", f"/api/v2/runs/{row['id']}/events")
    record = {"id": row["id"], "goal": goal, "status": row["status"], "error": row.get("error"),
        "elapsed_seconds": round(time.monotonic() - started, 2), "output": row.get("output"),
        "state": row.get("state"), "event_types": [event["type"] for event in events]}
    report["runs"].append(record)
    save()
    print(f"Run {row['id']} => {row['status']}", flush=True)
    return row, events


def main():
    health = request("GET", "/api/v2/health")
    check("real_services_ready", health.get("status") in {"ok", "ready", "healthy"}, health=health)
    suffix = uuid4().hex[:8]
    user = request("POST", "/api/v2/auth/register", json={"username": "smoke_" + suffix,
        "password": uuid4().hex, "display_name": "隔离冒烟测试"})
    project = request("POST", "/api/v2/workspaces", json={"name": "2026-10-31 简单真实测试 " + suffix})
    project_id = project["id"]
    thread = request("POST", "/api/v2/threads", json={"title": "简单真实测试", "project_id": project_id})
    report.update(user_id=user["id"], project_id=project_id, thread_id=thread["id"])
    save()
    # Explicit manual memory, then real background embedding/vector indexing.
    mode = request("GET", f"/api/v2/memory/projects/{project_id}/mode")
    mode = request("PUT", f"/api/v2/memory/projects/{project_id}/mode", json={"mode": "shadow",
        "base_revision": mode.get("revision", 0), "idempotency_key": str(uuid4())})
    request("PUT", f"/api/v2/memory/projects/{project_id}/mode", json={"mode": "on",
        "base_revision": mode.get("revision", 0), "idempotency_key": str(uuid4())})
    entry = request("POST", "/api/v2/memory/entries", json={"project_id": project_id,
        "content": "本项目实验资源限定为单张 RTX 4090，项目代号为松果-1031。",
        "fact_key": "hardware_gpu", "kind": "fact", "base_revision": 0, "idempotency_key": str(uuid4())})
    report["memory_entry"] = entry
    save()
    for _ in range(20):
        status = request("GET", f"/api/v2/memory/projects/{project_id}/status")
        if status.get("index", {}).get("pending", 1) == 0:
            break
        time.sleep(2)
    recalled = request("POST", "/api/v2/memory/search", json={"project_id": project_id, "query": "实验计算资源和显卡限制"})
    check("memory_real_semantic_recall", any(x["id"] == entry["id"] and x["method"] == "semantic"
        for x in recalled["entries"]), selection=recalled, index_status=status)
    # Ordinary exchange exercises the real intent model, main graph and persistence.
    greeting, events = run(thread["id"], "你好，只用一句话说明你可以协助哪些论文研究工作。")
    check("real_model_chat_and_router", greeting["status"] == "completed" and
        any("intent" in e["type"] for e in events), run_id=greeting["id"])
    # One short synthetic material is sufficient for a real specialist + MCP task.
    material = request("POST", f"/api/v2/workspaces/{project_id}/materials", files={"file": (
        "synthetic-ablation.txt", "这是人工构造的测试材料，不是真实研究结论。\n基线模型准确率80%，移除模块X后准确率75%。\n未提供样本数量、随机种子和误差范围。".encode(), "text/plain")})
    research, events = run(thread["id"],
        "请阅读所选测试材料，简要列出基线准确率、移除模块X后的准确率以及材料缺少的实验信息。只依据材料，不检索外部资料，不写文件。",
        {"selected_material_ids": [material["id"]], "allow_external_search": False})
    children = research.get("state", {}).get("subagents", [])
    accepted = [c for c in children if c.get("role") == "researcher" and c.get("review", {}).get("status") == "accepted"]
    evidence = research.get("state", {}).get("evidence", [])
    check("specialist_skill_mcp_handoff_review", research["status"] == "completed" and bool(accepted) and bool(evidence),
        run_id=research["id"], child_count=len(children), accepted_count=len(accepted), evidence_count=len(evidence))
    history = request("GET", f"/api/v2/threads/{thread['id']}/messages")
    report["history_before_restart"] = history
    history_messages = history.get("messages", history.get("items", []))
    check("checkpoint_history_read", bool(history_messages), history_keys=list(history))
    context = request("GET", f"/api/v2/threads/{thread['id']}/context")
    check("context_state_read", context.get("enabled") is True, context=context)
    # A short conversation should safely skip compression, while still using the durable queue.
    compact_payload = {"idempotency_key": str(uuid4())}
    compact = request("POST", f"/api/v2/threads/{thread['id']}/context/compact", json=compact_payload)
    duplicate = request("POST", f"/api/v2/threads/{thread['id']}/context/compact", json=compact_payload)
    deadline = time.monotonic() + 90
    while compact["status"] in {"queued", "running"} and time.monotonic() < deadline:
        time.sleep(2)
        compact = request("GET", f"/api/v2/runs/{compact['id']}")
    compact_context = request("GET", f"/api/v2/threads/{thread['id']}/context")
    check("short_history_compaction_queue", compact["status"] == "completed" and
        compact["id"] == duplicate["id"] and compact.get("user_message_id") is None,
        run_id=compact["id"], status=compact["status"], last_result=compact_context.get("last_result"))
    # Forgetting must block authoritative recall even before vector deletion finishes.
    current = request("GET", f"/api/v2/memory/entries/{entry['id']}")
    request("POST", f"/api/v2/memory/entries/{entry['id']}/forget", json={
        "base_revision": current["revision"], "idempotency_key": str(uuid4())})
    after = request("POST", "/api/v2/memory/search", json={"project_id": project_id, "query": "实验计算资源和显卡限制"})
    check("memory_forgotten_excluded", all(x["id"] != entry["id"] for x in after["entries"]))
    other = httpx.Client(base_url=BASE, timeout=30, trust_env=False)
    other.post("/api/v2/auth/register", json={"username": "other_" + suffix, "password": uuid4().hex}).raise_for_status()
    denied = other.get(f"/api/v2/threads/{thread['id']}/context")
    check("foreign_user_denied", denied.status_code in {403, 404}, status_code=denied.status_code)
    subprocess.run([sys.executable, str(Path(__file__).with_name("launch.py")), "restart", "api"], check=True)
    for _ in range(30):
        try:
            response = client.get("/api/v2/health")
            if response.status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(2)
    restored = request("GET", f"/api/v2/threads/{thread['id']}/messages")
    report["history_after_restart"] = restored
    stable = lambda items: [{key: value for key, value in item.items() if key != "created_at"} for item in items]
    check("history_survives_api_restart", stable(restored.get("messages", [])) == stable(history.get("messages", [])))
    check("history_message_timestamp_stable_across_compaction", [m.get("created_at") for m in restored.get("messages", [])]
        == [m.get("created_at") for m in history.get("messages", [])])
    forgotten = request("GET", f"/api/v2/memory/entries/{entry['id']}")
    check("memory_forgetting_survives_restart", forgotten["status"] == "forgotten")
    save()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        check("probe_execution", False, error=str(exc)[:1500])
        raise
    if any(not item["passed"] for item in report["checks"]):
        raise SystemExit(1)
