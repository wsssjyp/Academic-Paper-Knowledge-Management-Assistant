"""Collect allowlisted settings and checkpoint diagnostics from the test stack."""
from datetime import datetime
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/testing/unified-evaluation-2026-10-31"
CONTAINER = "paper-unified-evaluation-20261031-api-1"
FIELDS = ("chat_model", "embedding_model", "agent_max_tokens", "context_management_enabled",
    "context_work_budget", "context_model_window", "intent_router_mode", "sandbox_enabled", "sandbox_user_enabled")


def main():
    code = "from app.config import settings; import json; print(json.dumps({k:getattr(settings,k) for k in " + repr(FIELDS) + "}))"
    environment = {"observed_at": datetime.now().astimezone().isoformat(),
        "settings": json.loads(subprocess.check_output(["docker", "exec", CONTAINER, "python", "-c", code])),
        "migration_revision": subprocess.check_output(["docker", "exec", "paper-unified-evaluation-20261031-postgres-1",
            "psql", "-U", "smoke", "-d", "unified_acceptance", "-tAc", "select version_num from alembic_version"], text=True).strip()}
    (OUT / "environment.json").write_text(json.dumps(environment, indent=2) + "\n", encoding="utf-8")
    for profile in ("default20000", "configured500000", "retrieval500000"):
        data = json.loads((OUT / ("live-" + profile + ".json")).read_text(encoding="utf-8"))
        payload = subprocess.check_output(["docker", "exec", CONTAINER, "python", "/evaluation/checkpoint_probe.py",
            *[r["run"]["id"] for r in data["runs"]]])
        json.loads(payload)  # Reject invalid output; keep original UTF-8 bytes.
        (OUT / ("live-" + profile + "-checkpoints.json")).write_bytes(payload)
    print("Allowlisted environment and three checkpoint batches saved")


if __name__ == "__main__":
    main()
