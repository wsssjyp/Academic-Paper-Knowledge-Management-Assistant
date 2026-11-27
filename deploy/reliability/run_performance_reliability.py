"""Host orchestrator. Faults are restricted to the named disposable project."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "paper-perfrel-20261105"
DOCKER = os.environ.get("PERFREL_DOCKER") or shutil.which("docker") or r"D:\java\Docker\resources\bin\docker.exe"
COMPOSE_BIN = os.environ.get("PERFREL_COMPOSE") or str(Path(DOCKER).with_name("docker-compose.exe"))
COMPOSE = ([COMPOSE_BIN] if Path(COMPOSE_BIN).exists() else [DOCKER, "compose"]) + [
    "-f", str(ROOT / "deploy/compose.concurrency.yml"), "-p", PROJECT]
OUTPUT = ROOT / "docs/testing/performance-reliability-2026-11-05.json"


def command(args, *, timeout=240):
    result = subprocess.run(args, cwd=ROOT, capture_output=True, timeout=timeout,
        encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError((result.stderr + result.stdout)[-2500:])
    return result.stdout


def owned(service):
    ids = command([*COMPOSE, "ps", "-q", service]).split()
    if len(ids) != 1:
        raise RuntimeError(f"Expected one isolated {service} container")
    metadata = json.loads(command([DOCKER, "inspect", ids[0]]))[0]
    labels = metadata["Config"]["Labels"]
    if labels.get("com.docker.compose.project") != PROJECT or labels.get("com.docker.compose.service") != service:
        raise RuntimeError("Refusing to inject faults into unrelated containers")
    return ids[0]


def main():
    supplementary = sys.argv[1:] == ["--rag-stress"]
    report = json.loads(OUTPUT.read_text(encoding="utf-8")) if supplementary else {
        "started_at_utc": datetime.now(timezone.utc).isoformat(), "project": PROJECT,
        "git_base": command(["git", "rev-parse", "--short", "HEAD"]).strip(),
        "docker": json.loads(command([DOCKER, "info", "--format",
            '{"cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}},"version":"{{.ServerVersion}}"}'])),
        "image": command([DOCKER, "image", "inspect", "paper-assistant-concurrency:local", "--format", "{{.Id}}"]).strip(),
        "phases": {}, "faults": []}

    def save():
        OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def phase(name):
        print(f"Running {name}", flush=True)
        begin = time.perf_counter()
        raw = command([*COMPOSE, "run", "--rm", "-T", "--no-deps", "probe",
            "python", "/acceptance/performance_reliability.py", name], timeout=240)
        report["phases"][name] = json.loads(raw)
        report["phases"][name]["host_elapsed_seconds"] = round(time.perf_counter() - begin, 3)
        save()

    try:
        if supplementary:
            assert report["project"] == PROJECT
            owned("api")
            owned("mcp-tools")
            phase("rag_stress")
            report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
            return
        phase("prepare")
        phase("load")
        phase("baseline")
        api, mcp = owned("api"), owned("mcp-tools")
        begin = time.perf_counter()
        command([DOCKER, "kill", api, mcp])
        command([DOCKER, "start", api, mcp])
        phase("recovery")
        report["faults"].append({"name": "api_mcp_hard_restart",
            "fault_to_checks_complete_seconds": round(time.perf_counter() - begin, 3)})
        redis = owned("redis")
        command([DOCKER, "stop", redis])
        phase("redis_down")
        command([DOCKER, "start", redis])
        phase("redis_up")
        phase("rag")
        phase("rag_stress")
        report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    except Exception as exc:
        report["orchestration_error"] = str(exc)
        raise
    finally:
        save()
        print(f"Saved {OUTPUT}", flush=True)


if __name__ == "__main__":
    main()
