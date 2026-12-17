"""Explicit final batch after diagnosed isolated Windows command-path correction."""
import json
import os
from pathlib import Path
import subprocess
import time

OUT = Path(__file__).resolve().parent
APP = OUT / "frontend-app"
metadata_path = OUT / "frontend-metadata.json"
metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
config_path = OUT / "frontend-playwright.config.cjs"
config = config_path.read_text(encoding="utf-8")
(OUT / "frontend-config-before-final.cjs").write_text(config, encoding="utf-8")
command = "node node_modules/next/dist/bin/next dev -H 127.0.0.1 -p 28580"
config_path.write_text(config + "module.exports.webServer.command = " + json.dumps(command) + ";\n", encoding="utf-8")
old_result = OUT / "frontend-playwright.json"
if old_result.exists():
    old_result.rename(OUT / "frontend-playwright-setup-error.json")
env = os.environ.copy()
env.update({"NEXT_TELEMETRY_DISABLED": "1", "API_PROXY_URL": "http://127.0.0.1:1",
    "PHASE23_BROWSER_CHANNEL": "msedge", "PHASE22_BROWSER_CHANNEL": "msedge", "PHASE26_BROWSER_CHANNEL": "msedge",
    "CONTEXT_BROWSER_CHANNEL": "msedge", "NEXT_DIST_DIR": ".next"})
started = time.monotonic()
with (OUT / "frontend-playwright-final.log").open("x", encoding="utf-8") as log:
    try:
        done = subprocess.run(metadata["playwright_command"], cwd=APP, env=env,
            stdout=log, stderr=subprocess.STDOUT, timeout=840)
        code = done.returncode
        error = None
    except subprocess.TimeoutExpired:
        code = None
        error = "outer_wall_timeout"
metadata["final_batch"] = {"reason": "Parent explicitly authorized one precise command-path correction after prior setup failure.",
    "setup_errors_before_test_execution": ["grepInvert string rejected before tests", "Unicode-escaped absolute command path misread by shell before tests"],
    "webserver_command": command, "cwd": str(APP), "playwright_exit_code": code,
    "error": error, "wall_seconds": round(time.monotonic() - started, 3)}
metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps(metadata["final_batch"]))
