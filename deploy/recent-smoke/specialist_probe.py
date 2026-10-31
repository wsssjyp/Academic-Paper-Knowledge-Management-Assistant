"""One bounded specialist retry with an explicitly increased isolated Run budget."""
import json
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

import httpx
import probe as p


def main():
    p.REPORT = p.REPORT.with_name("recent-features-specialist-2026-10-31.json")
    p.report = {"date": "2026-10-31", "run_token_limit": 100000, "checks": [], "runs": []}
    suffix = uuid4().hex[:8]
    p.request("POST", "/api/v2/auth/register", json={"username": "specialist_" + suffix, "password": uuid4().hex})
    project = p.request("POST", "/api/v2/workspaces", json={"name": "简单资料验收 " + suffix})
    thread = p.request("POST", "/api/v2/threads", json={"title": "单材料单子任务", "project_id": project["id"]})
    material = p.request("POST", f"/api/v2/workspaces/{project['id']}/materials", files={"file": (
        "synthetic-ablation.txt", "人工构造的冒烟测试材料，不是真实论文结论。基线准确率80%，移除模块X后准确率75%。未报告样本量、随机种子和误差范围。".encode(), "text/plain")})
    p.report.update(project_id=project["id"], thread_id=thread["id"], material_id=material["id"])
    row, events = p.run(thread["id"], "请阅读所选材料，简要列出基线准确率、移除模块X后的准确率和缺失的实验信息。只读材料，不检索外部资料，不写文件。",
        {"selected_material_ids": [material["id"]], "allow_external_search": False})
    children = row.get("state", {}).get("subagents", [])
    if not children:
        children = list({e["payload"]["id"]: e["payload"] for e in events
            if e["type"] == "subtask.updated" and e["payload"].get("id")}.values())
    # The public child projection stores review next to its result.
    accepted = [c for c in children if c.get("role") == "researcher" and c.get("review", c.get("result", {}).get("review", {})).get("status") == "accepted"]
    evidence = row.get("state", {}).get("evidence", []) or [item for child in accepted
        for item in child.get("result", {}).get("evidence", [])]
    # Finished tool/subtask events are also authoritative when the run projection is compact.
    p.report["events"] = [e for e in events if e["type"] in {"tool.finished", "subtask.updated",
        "subtask.tool.finished", "intent.recognized", "run.completed", "run.lifecycle"}]
    p.check("specialist_skill_mcp_handoff_review", row["status"] == "completed" and bool(accepted) and bool(evidence),
        status=row["status"], accepted_count=len(accepted), evidence_count=len(evidence))
    child_tools = [e["payload"] for e in events if e["type"] == "subtask.tool.finished"]
    for name, tool in (("child_pinned_skill_read", "read_subagent_skill"),
                       ("child_real_mcp_material_read", "project_material_read")):
        p.check(name, any(t.get("tool_name") == tool and t.get("status") == "ok" for t in child_tools))
    p.check("child_handoff_with_evidence_accepted", any(c.get("result", {}).get("handoff", {}).get("status") == "ready"
        and c.get("result", {}).get("evidence") for c in accepted))
    before = p.request("GET", f"/api/v2/threads/{thread['id']}/messages")
    subprocess.run([sys.executable, str(Path(__file__).with_name("launch.py")), "restart", "api"], check=True)
    for _ in range(30):
        try:
            if p.client.get("/api/v2/health").status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(2)
    after = p.request("GET", f"/api/v2/threads/{thread['id']}/messages")
    p.report["history_before_restart"] = before
    p.report["history_after_restart"] = after
    p.check("history_survives_api_restart", bool(before.get("messages")) and before["messages"] == after.get("messages"))
    p.save()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        p.check("specialist_probe_execution", False, error=str(exc)[:1500])
        raise
    if any(not item["passed"] for item in p.report["checks"]):
        raise SystemExit(1)
