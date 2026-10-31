"""Host-side, bounded failover and logical backup/restore checks for this stack only."""
import json
import subprocess
import time
from pathlib import Path
from uuid import uuid4


PROJECT = "paper-reliability-acceptance"
COMPOSE = ["docker", "compose", "-p", PROJECT, "-f",
    str(Path(__file__).resolve().parents[1] / "compose.reliability.yml")]


def run(args, *, input=None):
    result = subprocess.run(args, input=input, capture_output=True, timeout=180)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace")[-2000:])
    return result.stdout


def owned_container(service):
    ids = run([*COMPOSE, "ps", "-q", service]).decode().split()
    if service in {"api", "mcp-tools"} and len(ids) != 2:
        raise RuntimeError("Two running replicas are required before fault injection")
    identifier = ids[0]
    metadata = json.loads(run(["docker", "inspect", identifier]))[0]
    labels = metadata["Config"]["Labels"]
    if labels.get("com.docker.compose.project") != PROJECT or labels.get("com.docker.compose.service") != service:
        raise RuntimeError("Refusing to inject faults into an unrelated container")
    return identifier


def smoke():
    return run([*COMPOSE, "run", "--rm", "--no-deps", "acceptance"]).decode().strip()


def main():
    checks = {"initial_smoke": smoke()}
    api, mcp = owned_container("api"), owned_container("mcp-tools")
    try:
        run(["docker", "kill", api, mcp])
        time.sleep(5)  # Allow readiness probes to remove failed replicas.
        checks["surviving_replicas"] = smoke()
    finally:
        run(["docker", "start", api, mcp])
    checks["recovered_replicas"] = smoke()
    postgres = owned_container("postgres")
    restore_db = "reliability_restore_" + uuid4().hex[:12]
    marker = uuid4().hex
    pg = ["docker", "exec", "-e", "PGPASSWORD=test-only-password", postgres]
    sql = ("CREATE SCHEMA IF NOT EXISTS reliability_acceptance; "
        "CREATE TABLE IF NOT EXISTS reliability_acceptance.backup_marker(id text PRIMARY KEY); "
        f"INSERT INTO reliability_acceptance.backup_marker VALUES ('{marker}');")
    run([*pg, "psql", "-v", "ON_ERROR_STOP=1", "-U", "reliability", "-d", "reliability", "-c", sql])
    dump = run([*pg, "pg_dump", "-U", "reliability", "-d", "reliability", "--no-owner"])
    run([*pg, "createdb", "-U", "reliability", restore_db])
    try:
        run(["docker", "exec", "-i", "-e", "PGPASSWORD=test-only-password", postgres,
            "psql", "-v", "ON_ERROR_STOP=1", "-U", "reliability", "-d", restore_db], input=dump)
        restored = run([*pg, "psql", "-At", "-U", "reliability", "-d", restore_db,
            "-c", f"SELECT count(*) FROM reliability_acceptance.backup_marker WHERE id='{marker}'"])
        assert restored.strip() == b"1"
        checks["logical_backup_restore"] = "passed"
    finally:
        run([*pg, "dropdb", "-U", "reliability", restore_db])
    checks["scope"] = "Isolated readiness, MCP protocol, failover and logical DB restore; no real model/SSE/Run failover claim"
    print(json.dumps(checks, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
