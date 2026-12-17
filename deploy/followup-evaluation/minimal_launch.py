"""Fresh isolated stack for the bounded repair regression; no old evidence writes."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("launch", Path(__file__).with_name("launch.py"))
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)
launch.PROJECT = "paper-minimal-retest-20261103"
launch.VOLUME = launch.PROJECT + "_files"
launch.OUT = launch.ROOT / "docs/testing/minimal-retest-2026-11-03"
launch.OUT.mkdir(exist_ok=True)
mount = "/var/lib/docker/volumes/" + launch.VOLUME + "/_data"
config, env = launch.configuration(mount)
# Retain the previously accepted exact-provider capability configuration privately.
old = json.loads(subprocess.check_output([launch.DOCKER, "inspect", "paper-followup-evaluation-20261102-api-1"], text=True))[0]
old_env = dict(item.split("=", 1) for item in old["Config"]["Env"] if "=" in item)
env["FOLLOWUP_MODEL_CAPABILITIES_JSON"] = old_env["MODEL_CAPABILITIES_JSON"]
config["services"]["api"]["ports"] = ["127.0.0.1:28980:8000"]
config["services"]["sandbox-server"]["ports"] = ["127.0.0.1:28990:8090"]
target = launch.OUT / "compose.json"
target.write_text(json.dumps(config, indent=2), encoding="utf-8")
compose = [launch.COMPOSE] if Path(launch.COMPOSE).is_file() else [launch.DOCKER, "compose"]
subprocess.run([*compose, "-p", launch.PROJECT, "-f", str(target), *sys.argv[1:]], env=env, cwd=launch.ROOT, check=True)
