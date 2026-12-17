"""Run queue acceptance against disposable, labelled PostgreSQL/RabbitMQ containers.

No application Compose project, existing vhost, volume or database is used.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4


def run(docker: str, report_dir: Path, dependency_dir: Path | None, tests: list[str] | None = None) -> int:
    owner = uuid4().hex
    containers = []
    report_dir.mkdir(parents=True, exist_ok=True)
    result = {"owner": owner, "status": "started", "cleanup": [],
              "services": ["PostgreSQL 16", "RabbitMQ 4.4.0"],
              "scope": "queue protocol, SQL dispatch, maintenance and compilation recovery; no model/Qdrant/sandbox"}

    def command(*args, check=True, timeout=45):
        completed = subprocess.run([docker, *args], capture_output=True, text=True, timeout=timeout)
        if check and completed.returncode:
            raise RuntimeError(completed.stderr.strip())
        return completed

    def create(label, image, port, environment):
        name = f"paper-queue-test-{label}-{owner[:12]}"
        # Keep stopped containers during fault injection so they can restart.
        # Their anonymous volumes are removed only during owned cleanup below.
        args = ["run", "--detach", "--name", name,
                "--label", f"paper-assistant.queue-test={owner}",
                "--publish", f"127.0.0.1::{port}"]
        for key, value in environment.items():
            args.extend(["--env", f"{key}={value}"])
        container = command(*args, image).stdout.strip()
        containers.append(container)
        address = command("port", container, f"{port}/tcp").stdout.strip()
        return container, int(address.rsplit(":", 1)[1])

    def ready(container, *probe):
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if command("exec", container, *probe, check=False, timeout=10).returncode == 0:
                return
            time.sleep(1)
        raise TimeoutError("Disposable test service did not become ready")

    try:
        pg, pg_port = create("postgres", "postgres:16-alpine", 5432, {
            "POSTGRES_DB": "phase21_queue_test", "POSTGRES_USER": "queue_test",
            "POSTGRES_PASSWORD": "isolated-test-only"})
        rabbit, rabbit_port = create("rabbit", "rabbitmq:4.4.0-management", 5672, {
            "RABBITMQ_DEFAULT_USER": "queue_test", "RABBITMQ_DEFAULT_PASS": "isolated-test-only",
            "RABBITMQ_DEFAULT_VHOST": f"queue-test-{owner}"})
        ready(pg, "pg_isready", "-U", "queue_test", "-d", "phase21_queue_test")
        ready(rabbit, "rabbitmq-diagnostics", "-q", "check_port_connectivity")
        env = {**os.environ,
               "PHASE21_POSTGRES_TEST_URL": f"postgresql+asyncpg://queue_test:isolated-test-only@127.0.0.1:{pg_port}/phase21_queue_test",
               "TEST_TASK_RABBITMQ_URL": f"amqp://queue_test:isolated-test-only@127.0.0.1:{rabbit_port}/queue-test-{owner}",
               "TASK_TEST_RABBIT_CONTAINER": rabbit, "TASK_TEST_CONTAINER_OWNER": owner,
               "TASK_TEST_DOCKER": docker,
               "TASK_TEST_RABBIT_CONTAINER": rabbit, "TASK_TEST_CONTAINER_OWNER": owner,
               "TASK_TEST_DOCKER": docker,
               "PYTHONIOENCODING": "utf-8"}
        if dependency_dir:
            env["PYTHONPATH"] = str(dependency_dir.resolve()) + os.pathsep + env.get("PYTHONPATH", "")
        tests = tests or ["tests/test_task_dispatch_broker.py", "tests/test_task_dispatch_postgres.py",
                          "tests/test_task_queue_health.py", "tests/test_phase23_compile_postgres.py"]
        result["tests"] = tests
        with (report_dir / "pytest.log").open("w", encoding="utf-8") as output:
            completed = subprocess.run([sys.executable, "-m", "pytest", *tests,
                                        "-q", "-p", "no:cacheprovider", "--junitxml", str(report_dir / "junit.xml")],
                                       cwd=Path(__file__).resolve().parents[1], env=env,
                                       stdout=output, stderr=subprocess.STDOUT, timeout=600)
        result.update(status="passed" if completed.returncode == 0 else "failed", exit_code=completed.returncode)
    except Exception as exc:
        result.update(status="failed", error=type(exc).__name__)
        print(f"Acceptance stopped: {type(exc).__name__}: {exc}", flush=True)
    finally:
        for container in reversed(containers):
            # Only remove exact IDs created by this invocation after checking ownership.
            try:
                inspected = command("inspect", container, "--format", "{{json .Config.Labels}}", check=False)
                if inspected.returncode and "no such object" in inspected.stderr.lower():
                    result["cleanup"].append("owned_container_already_removed")
                    continue
                if inspected.returncode:
                    raise RuntimeError("Container ownership inspection failed")
                labels = json.loads(inspected.stdout)
                if labels.get("paper-assistant.queue-test") != owner:
                    raise RuntimeError("Refusing cleanup: test container ownership mismatch")
                command("rm", "--force", "--volumes", container)
                result["cleanup"].append("removed_owned_container_and_anonymous_volumes")
            except Exception as exc:
                result["status"] = "failed"
                result["cleanup"].append(f"cleanup_failed:{type(exc).__name__}")
        (report_dir / "report.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result, indent=2), flush=True)
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docker", default=shutil.which("docker") or "docker")
    parser.add_argument("--report-dir", type=Path, required=True)
    parser.add_argument("--dependency-dir", type=Path)
    parser.add_argument("--tests", nargs="+", help="Optional bounded set of pytest paths/node IDs")
    args = parser.parse_args()
    sys.exit(run(args.docker, args.report_dir.resolve(), args.dependency_dir, args.tests))
