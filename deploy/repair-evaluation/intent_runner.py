"""Bounded live holdout evaluation using the existing production capture/scorer."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/testing/unified-repair-2026-11-02"
BACKEND = ROOT / "backend"
SAFE_ENV = {"CONTEXT_MANAGEMENT_ENABLED": "false", "INTENT_ROUTER_MODE": "off",
            "SANDBOX_ENABLED": "false", "SANDBOX_USER_ENABLED": "false",
            "ENABLE_WORKERS": "false", "PYTHONIOENCODING": "utf-8"}
os.environ.update(SAFE_ENV)
sys.path.insert(0, str(BACKEND))
from app.config import settings
from app.agent.intent.router import PROMPT_VERSION

FILES = ["scripts/predict_intent_router.py", "scripts/evaluate_intent_router.py",
         "tests/fixtures/intent_router/holdout.jsonl", "tests/fixtures/intent_router/README.md",
         "app/agent/intent/router.py", "app/agent/intent/contracts.py", "app/agent/llm.py",
         "app/agent/context/integration.py", "app/agent/context/budget.py",
         "app/agent/governance.py", "app/config.py"]

def hashes():
    return {f"backend/{name}": hashlib.sha256((BACKEND / name).read_bytes()).hexdigest() for name in FILES}

def main():
    started = time.monotonic()
    metadata = {"started_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                "environment_overrides": SAFE_ENV, "model": settings.chat_model,
                "prompt_version": PROMPT_VERSION, "credentials_configured": bool(settings.resolved_chat_api_key),
                "source_sha256_before": hashes(), "maximum_cases": 80,
                "wall_timeout_seconds": 1200, "temperature": 0, "provider_retries": 0,
                "per_call_timeout_seconds": 20, "max_schema_corrections": 1,
                "gold_label_status": "agent_authored_not_independently_human_validated"}
    prediction = OUT / "intent-predictions.jsonl"
    capture = [sys.executable, "scripts/predict_intent_router.py", "--live", "--split", "holdout",
               "--model", settings.chat_model, "--output", str(prediction)]
    score = [sys.executable, "scripts/evaluate_intent_router.py", "--split", "holdout",
             "--predictions", str(prediction), "--output", str(OUT / "intent-report.json")]
    metadata.update(capture_command=capture, scorer_command=score)
    (OUT / "intent-metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (OUT / "intent-command.log").open("x", encoding="utf-8") as log:
        try:
            done = subprocess.run(capture, cwd=BACKEND, env=os.environ.copy(), stdout=log, stderr=subprocess.STDOUT,
                                  timeout=1200)
            metadata["capture_exit_code"] = done.returncode
        except subprocess.TimeoutExpired:
            metadata["capture_error"] = "outer_wall_timeout"
        if prediction.exists():
            done = subprocess.run(score, cwd=BACKEND, env=os.environ.copy(), stdout=log, stderr=subprocess.STDOUT,
                                  timeout=60)
            metadata["scorer_exit_code"] = done.returncode
    metadata.update(finished_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                    wall_seconds=round(time.monotonic() - started, 3), source_sha256_after=hashes())
    metadata["sources_unchanged"] = metadata["source_sha256_before"] == metadata["source_sha256_after"]
    (OUT / "intent-metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: metadata.get(k) for k in ("capture_exit_code", "scorer_exit_code", "wall_seconds", "sources_unchanged")}))

if __name__ == "__main__":
    main()
