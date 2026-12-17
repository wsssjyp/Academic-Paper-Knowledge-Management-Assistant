"""Inventory new evidence and verify scoped cleanup without deleting retained volumes."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/testing/unified-repair-2026-11-02"
PROJECT = "paper-repair-evaluation-20261102"


def main():
    containers, volumes, docker_error = None, None, None
    if "--inventory-only" not in sys.argv:
        try:
            containers = subprocess.check_output(["docker", "ps", "-a", "--filter", "label=com.docker.compose.project=" + PROJECT, "--format", "{{.Names}}"], text=True, timeout=10).splitlines()
            volumes = subprocess.check_output(["docker", "volume", "ls", "--filter", "name=" + PROJECT, "--format", "{{.Name}}"], text=True, timeout=10).splitlines()
        except (subprocess.SubprocessError, OSError) as exc:
            docker_error = type(exc).__name__
    cleanup = {"observed_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), "project": PROJECT,
               "remaining_project_containers": containers, "retained_test_volumes": volumes,
               "compose_down_without_volume_deletion": (not containers) if containers is not None else None,
               "docker_observation_error": docker_error,
               "application_data_change_audit": "not_performed",
               "authorized_scope_declaration": "Harness targets only isolated evaluation project/database/volumes; no ordinary application data mutation was requested or intentionally performed. This declaration is not an audit of all application data."}
    if "--inventory-only" not in sys.argv:
        (OUT / "cleanup.json").write_text(json.dumps(cleanup, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sys.path.insert(0, str(ROOT / "backend"))
    from app.config import settings
    secrets = [value.encode() for value in (settings.resolved_chat_api_key, settings.resolved_embedding_api_key) if value and len(value) >= 12]
    artifacts, leaked = [], []
    paths = []
    for directory, dirs, files in os.walk(OUT, followlinks=False):
        dirs[:] = [name for name in dirs if name not in {".taste-skill", "__pycache__", "node_modules"}
                   and not name.startswith("frontend-app-")
                   and not os.path.islink(Path(directory) / name)
                   and not (getattr(os.path, "isjunction", lambda p: bool(os.lstat(p).st_file_attributes & 0x400))(Path(directory) / name))]
        paths.extend(Path(directory) / name for name in files if name != "evidence-manifest.json")
    for path in sorted(paths):
        if not path.is_file() or path.is_symlink():
            continue
        data = path.read_bytes()
        name = path.relative_to(OUT).as_posix()
        if any(secret in data for secret in secrets):
            leaked.append(name)
        artifacts.append({"path": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    if leaked:
        raise RuntimeError("Provider credential found in evidence; do not publish: " + repr(leaked))
    (OUT / "evidence-manifest.json").write_text(json.dumps({"provider_secret_scan_passed": True, "artifact_count": len(artifacts), "artifacts": artifacts}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"remaining_containers": len(containers) if containers is not None else None, "retained_volumes": len(volumes) if volumes is not None else None, "artifact_count": len(artifacts), "provider_secret_scan_passed": True}))


if __name__ == "__main__":
    main()
