"""Bounded offline regression; explicit service isolation and immutable evidence."""
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[2]
BACKEND = ROOT / "backend"
spec = importlib.util.spec_from_file_location("baseline_offline", OUT.parent / "unified-evaluation-2026-10-31/offline-run.py")
baseline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(baseline)
MODULES = list(dict.fromkeys(baseline.MODULES + ["test_runtime_repair.py", "test_subtask_repair.py", "test_intent_repair.py",
    "test_context_budget_repair.py",
    "test_governance.py", "test_tool_reliability.py", "test_phase25_reviews.py", "test_phase25_managed_skills.py",
    "test_phase21_lifecycle.py", "test_phase21_graph.py", "test_phase21_api.py", "test_model_budget.py", "test_context_execution_projection.py"]))
env = os.environ.copy()
env.update(baseline.ENV)
env["PYTHONIOENCODING"] = "utf-8"
env["MODEL_BUDGET_ENABLED"] = "false"

def hashes():
    paths = list((BACKEND / "app/agent").rglob("*.py")) + list((BACKEND / "app/reliability").rglob("*.py"))
    paths += [BACKEND / "tests" / p for p in MODULES]
    return {str(p.relative_to(ROOT)).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}

if __name__ == "__main__":
    label = sys.argv[1] if len(sys.argv) > 1 else "offline"
    if label not in {"offline", "offline-final", "offline-release"}:
        raise SystemExit("Use offline, offline-final or offline-release")
    before = hashes()
    command = [sys.executable, "-m", "pytest", *["tests/" + p for p in MODULES], "-q", "-ra",
               "--junitxml=" + str(OUT / (label + "-junit.xml"))]
    started = time.monotonic()
    manifest = {"started_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), "command": command,
                "environment_overrides": baseline.ENV, "source_sha256_before": before}
    with (OUT / (label + "-pytest.log")).open("x", encoding="utf-8") as log:
        result = subprocess.run(command, cwd=BACKEND, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=600)
    cases = list(ET.parse(OUT / (label + "-junit.xml")).getroot().iter("testcase"))
    counts = {"tests": len(cases), "passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    issues = []
    for case in cases:
        status = "passed"
        for tag, status_label in (("failure", "failed"), ("error", "errors"), ("skipped", "skipped")):
            node = case.find(tag)
            if node is not None:
                status = status_label
                issues.append({"module": case.get("classname"), "name": case.get("name"),
                               "status": status, "message": node.get("message")})
                break
        counts[status] += 1
    after = hashes()
    summary = {**counts, "exit_code": result.returncode, "wall_seconds": round(time.monotonic() - started, 3),
               "issues": issues, "source_changed": before != after,
               "scope": "controlled-model offline regression; no live service acceptance"}
    manifest["source_sha256_after"] = after
    (OUT / (label + "-manifest.json")).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / (label + "-summary.json")).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    sys.exit(result.returncode)

