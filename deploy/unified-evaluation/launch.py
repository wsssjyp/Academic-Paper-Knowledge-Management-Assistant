"""Dedicated evaluation stack; no application volumes or persisted provider keys."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "paper-unified-evaluation-20261031"
VOLUME = PROJECT + "_files"
sys.path.insert(0, str(ROOT / "backend"))
from app.config import settings


def main():
    subprocess.run(["docker", "volume", "create", VOLUME], check=True, capture_output=True)
    mountpoint = subprocess.check_output(["docker", "volume", "inspect", VOLUME,
        "--format", "{{.Mountpoint}}"], text=True).strip()
    assert mountpoint.startswith("/var/lib/docker/volumes/" + PROJECT)
    source = ROOT / "deploy/recent-smoke/compose.json"
    config = json.loads(source.read_text(encoding="utf-8"))
    config["name"] = PROJECT
    env = os.environ.copy()
    for name, value in {
        "SMOKE_CHAT_API_KEY": settings.resolved_chat_api_key,
        "SMOKE_CHAT_BASE_URL": settings.chat_base_url or "",
        "SMOKE_CHAT_MODEL": settings.chat_model,
        "SMOKE_EMBEDDING_API_KEY": settings.resolved_embedding_api_key,
        "SMOKE_EMBEDDING_BASE_URL": settings.embedding_base_url,
        "SMOKE_EMBEDDING_MODEL": settings.embedding_model,
    }.items():
        env[name] = value or ""
    for name, service in config["services"].items():
        service.pop("build", None)
        if "environment" not in service:
            continue
        values = service["environment"]
        values.update(POSTGRES_URL="postgresql+asyncpg://smoke:smoke-only@postgres:5432/unified_acceptance",
            POSTGRES_DB="unified_acceptance") if name == "postgres" else None
        if name == "postgres":
            service["healthcheck"]["test"][-1] = "pg_isready -U smoke -d unified_acceptance"
            values.pop("POSTGRES_URL", None)
            continue
        values.update(SANDBOX_ENABLED="true", SANDBOX_USER_ENABLED="true",
            SANDBOX_API_URL="http://sandbox-server:8090", SANDBOX_API_KEY="unified-eval-isolated-control-key-20261031",
            SANDBOX_USE_SERVER_PROXY="true", SANDBOX_IMAGE="paper-assistant-sandbox:compile-ready-20261025",
            SANDBOX_STORAGE_ROOT=mountpoint, WORKSPACE_STORAGE_DIR=mountpoint + "/projects",
            UPLOAD_DIR=mountpoint + "/uploads", ARTIFACT_DIR=mountpoint + "/artifacts",
            POSTGRES_URL="postgresql+asyncpg://smoke:smoke-only@postgres:5432/unified_acceptance")
        service["volumes"] = [str((source.parent / v.split(":")[0]).resolve()).replace("\\", "/") + ":" + ":".join(v.split(":")[1:])
            if v.startswith(".") else v for v in service.get("volumes", [])]
        service["volumes"] += ["smoke_files:" + mountpoint,
            str(ROOT / "deploy/unified-evaluation").replace("\\", "/") + ":/evaluation:ro",
            str(ROOT / "docs/testing/unified-evaluation-2026-10-31").replace("\\", "/") + ":/evaluation-output"]
        if name == "api":
            service["ports"] = ["127.0.0.1:28480:8000"]
    config["volumes"]["smoke_files"] = {"name": VOLUME}
    config["volumes"]["sandbox_control"] = {}
    config["services"]["sandbox-server"] = {
        "image": "paper-assistant-sandbox-server:1.1.1",
        "environment": {"SANDBOX_API_KEY": "unified-eval-isolated-control-key-20261031",
            "SANDBOX_STORAGE_ROOT": mountpoint, "SANDBOX_DOCKER_DESKTOP": "true"},
        "ports": ["127.0.0.1:28490:8090"],
        "volumes": ["/var/run/docker.sock:/var/run/docker.sock", "sandbox_control:/srv/opensandbox",
            "smoke_files:" + mountpoint,
            str(ROOT / "deploy/sandbox/start_server.py").replace("\\", "/") + ":/opt/paper/start_server.py:ro",
            str(ROOT / "deploy/sandbox/server.toml").replace("\\", "/") + ":/opt/paper/server.toml:ro"],
        "extra_hosts": ["host.docker.internal:host-gateway"]}
    # The document contains only variable references for provider credentials.
    generated = Path(__file__).with_name("generated-compose.json")
    generated.write_text(json.dumps(config, indent=2), encoding="utf-8")
    subprocess.run(["docker", "compose", "-f", str(generated), *sys.argv[1:]], env=env, cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
