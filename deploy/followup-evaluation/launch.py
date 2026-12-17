"""Independent follow-up acceptance stack; credentials stay in child env only.

--prepare-only writes the compose definition without creating any Docker object.
Other arguments are passed to compose after verifying the dedicated file volume.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "paper-followup-evaluation-20261102"
VOLUME = PROJECT + "_files"
OUT = ROOT / "docs/testing/unified-followup-2026-11-02"
DOCKER = os.environ.get("FOLLOWUP_DOCKER") or shutil.which("docker") or r"D:\java\Docker\resources\bin\docker.exe"
COMPOSE = os.environ.get("FOLLOWUP_COMPOSE") or str(Path(DOCKER).parent.parent / "cli-plugins" / "docker-compose.exe")
sys.path.insert(0, str(ROOT / "backend"))
from app.config import settings


def configuration(mountpoint):
    source = ROOT / "deploy/recent-smoke/compose.json"
    config = json.loads(source.read_text(encoding="utf-8"))
    config["name"] = PROJECT
    env = os.environ.copy()
    for key, value in {
        "SMOKE_CHAT_API_KEY": settings.resolved_chat_api_key,
        "SMOKE_CHAT_BASE_URL": settings.chat_base_url or "",
        "SMOKE_CHAT_MODEL": settings.chat_model,
        "SMOKE_EMBEDDING_API_KEY": settings.resolved_embedding_api_key,
        "SMOKE_EMBEDDING_BASE_URL": settings.embedding_base_url,
        "SMOKE_EMBEDDING_MODEL": settings.embedding_model,
    }.items():
        env[key] = value or ""
    env.setdefault("FOLLOWUP_MODEL_CAPABILITIES_JSON", settings.model_capabilities_json)
    parser_settings = ("pdf_preprocess_strategy", "ghostscript_executable", "ghostscript_timeout",
        "mineru_base_url", "mineru_max_bytes", "mineru_max_pages", "mineru_poll_interval",
        "mineru_batch_timeout", "mineru_language", "mineru_concurrency")
    for key in parser_settings:
        env["FOLLOWUP_" + key.upper()] = str(getattr(settings, key))
    for name, service in config["services"].items():
        service.pop("build", None)
        values = service.get("environment")
        if values is None:
            continue
        if name == "postgres":
            values["POSTGRES_DB"] = "followup_acceptance"
            service["healthcheck"]["test"][-1] = "pg_isready -U smoke -d followup_acceptance"
            continue
        values.update(
            POSTGRES_URL="postgresql+asyncpg://smoke:smoke-only@postgres:5432/followup_acceptance",
            QDRANT_COLLECTION="followup_acceptance_papers",
            MCP_INTERNAL_SECRET="followup-isolated-local-test-secret-20261102",
            MODEL_BUDGET_ENABLED="true", MODEL_CAPABILITIES_JSON="${FOLLOWUP_MODEL_CAPABILITIES_JSON}",
            SANDBOX_ENABLED="true", SANDBOX_USER_ENABLED="true",
            SANDBOX_API_URL="http://sandbox-server:8090",
            SANDBOX_API_KEY="followup-isolated-control-key-20261102",
            SANDBOX_USE_SERVER_PROXY="true", SANDBOX_IMAGE="paper-assistant-sandbox:compile-ready-20261025",
            SANDBOX_STORAGE_ROOT=mountpoint, WORKSPACE_STORAGE_DIR=mountpoint + "/projects",
            UPLOAD_DIR=mountpoint + "/uploads", ARTIFACT_DIR=mountpoint + "/artifacts")
        for key in parser_settings:
            if key != "ghostscript_executable":
                values[key.upper()] = "${FOLLOWUP_" + key.upper() + "}"
        values.pop("AGENT_MAX_TOKENS", None)
        values.pop("AGENT_MAX_COST", None)
        if os.environ.get("FOLLOWUP_AGENT_MAX_TOKENS"):
            values["AGENT_MAX_TOKENS"] = "${FOLLOWUP_AGENT_MAX_TOKENS}"
        service["volumes"] = [
            str((source.parent / item.split(":")[0]).resolve()).replace("\\", "/") + ":" + ":".join(item.split(":")[1:])
            if item.startswith(".") else item for item in service.get("volumes", [])]
        service["volumes"] += ["smoke_files:" + mountpoint,
            str(ROOT / "deploy/unified-evaluation").replace("\\", "/") + ":/evaluation:ro",
            str(ROOT / "deploy/followup-evaluation").replace("\\", "/") + ":/followup:ro",
            str(OUT).replace("\\", "/") + ":/evaluation-output"]
        if name == "api":
            service["ports"] = ["127.0.0.1:28880:8000"]
    config["volumes"] = {key: {"name": PROJECT + "_" + key} for key in config["volumes"]}
    config["volumes"]["smoke_files"] = {"name": VOLUME}
    config["volumes"]["sandbox_control"] = {"name": PROJECT + "_sandbox_control"}
    config["services"]["sandbox-server"] = {
        "image": "paper-assistant-sandbox-server:1.1.1",
        "environment": {"SANDBOX_API_KEY": "followup-isolated-control-key-20261102",
            "SANDBOX_STORAGE_ROOT": mountpoint, "SANDBOX_DOCKER_DESKTOP": "true"},
        "ports": ["127.0.0.1:28890:8090"],
        "volumes": ["/var/run/docker.sock:/var/run/docker.sock", "sandbox_control:/srv/opensandbox",
            "smoke_files:" + mountpoint,
            str(ROOT / "deploy/sandbox/start_server.py").replace("\\", "/") + ":/opt/paper/start_server.py:ro",
            str(ROOT / "deploy/sandbox/server.toml").replace("\\", "/") + ":/opt/paper/server.toml:ro"],
        "extra_hosts": ["host.docker.internal:host-gateway"]}
    return config, env


def main():
    prepare = sys.argv[1:] == ["--prepare-only"]
    root = subprocess.check_output([DOCKER, "info", "--format", "{{.DockerRootDir}}"], text=True, timeout=20).strip()
    if root != "/var/lib/docker":
        raise RuntimeError("Unexpected Docker volume root; inspect before preparing acceptance")
    mountpoint = root + "/volumes/" + VOLUME + "/_data"
    if not prepare:
        subprocess.run([DOCKER, "volume", "create", VOLUME], check=True, capture_output=True, timeout=20)
        actual = subprocess.check_output([DOCKER, "volume", "inspect", VOLUME, "--format", "{{.Mountpoint}}"], text=True, timeout=20).strip()
        if actual != mountpoint:
            raise RuntimeError("Dedicated volume path mismatch")
    config, env = configuration(mountpoint)
    generated = Path(__file__).with_name("generated-compose.json")
    generated.write_text(json.dumps(config, indent=2), encoding="utf-8")
    if prepare:
        print("Prepared isolated compose; no containers, volumes or services created")
        return
    compose = [COMPOSE] if Path(COMPOSE).is_file() else [DOCKER, "compose"]
    subprocess.run([*compose, "-p", PROJECT, "-f", str(generated), *sys.argv[1:]],
        env=env, cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
