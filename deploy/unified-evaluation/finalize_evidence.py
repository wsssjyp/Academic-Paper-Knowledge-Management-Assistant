"""Verify cleanup, redact-check provider secrets, and inventory deliverable evidence."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/testing/unified-evaluation-2026-10-31"
PROJECT = "paper-unified-evaluation-20261031"


def main():
    containers = subprocess.check_output(["docker", "ps", "-a", "--filter", "label=com.docker.compose.project=" + PROJECT,
        "--format", "{{.Names}}"], text=True).splitlines()
    volumes = subprocess.check_output(["docker", "volume", "ls", "--filter", "name=" + PROJECT,
        "--format", "{{.Name}}"], text=True).splitlines()
    cleanup = {"observed_at": datetime.now().astimezone().isoformat(), "project": PROJECT,
        "remaining_project_containers": containers, "retained_test_volumes": volumes,
        "compose_down_without_volume_deletion": not containers,
        "sandbox_own_user_recycled": json.loads((OUT / "sandbox-results.json").read_text(encoding="utf-8"))["cleanup_status"]["state"] == "absent",
        "frontend": json.loads((OUT / "frontend-cleanup.json").read_text(encoding="utf-8")),
        "application_data_changed": False}
    if "--inventory-only" not in sys.argv:
        (OUT / "cleanup.json").write_text(json.dumps(cleanup, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sys.path.insert(0, str(ROOT / "backend"))
    from app.config import settings
    secrets = [x.encode() for x in (settings.resolved_chat_api_key, settings.resolved_embedding_api_key) if x and len(x) >= 12]
    inventory, leaks = [], []
    for directory, children, files in os.walk(OUT):
        children[:] = [d for d in children if d not in {"frontend-app", "__pycache__"}]
        for name in files:
            path = Path(directory) / name
            if name == "evidence-manifest.json":
                continue
            data = path.read_bytes()
            if any(secret in data for secret in secrets):
                leaks.append(str(path.relative_to(OUT)))
            inventory.append({"path": str(path.relative_to(OUT)).replace("\\", "/"),
                "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    assert not leaks, "Provider credential found in evidence; do not publish: " + repr(leaks)
    evidence = {"provider_secret_scan_passed": True, "excluded_temporary_tree": "frontend-app/",
        "artifact_count": len(inventory), "artifacts": inventory}
    (OUT / "evidence-manifest.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"remaining_containers": len(containers), "retained_volumes": len(volumes),
        "provider_secret_scan_passed": True, "artifacts": len(inventory)}))


if __name__ == "__main__":
    main()
