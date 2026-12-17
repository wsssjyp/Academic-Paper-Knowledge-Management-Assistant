"""One environment-only correction; preserve the initial configuration failure."""
import json
import os
from pathlib import Path
import subprocess
import time

OUT = Path(__file__).resolve().parent
APP = OUT / "frontend-app"
metadata_path = OUT / "frontend-metadata.json"
metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
env = os.environ.copy()
env.update({"NEXT_TELEMETRY_DISABLED": "1", "API_PROXY_URL": "http://127.0.0.1:1",
    "PHASE23_BROWSER_CHANNEL": "msedge", "PHASE22_BROWSER_CHANNEL": "msedge", "PHASE26_BROWSER_CHANNEL": "msedge",
    "CONTEXT_BROWSER_CHANNEL": "msedge", "NEXT_DIST_DIR": ".next"})
started = time.monotonic()
with (OUT / "frontend-playwright-retry.log").open("x", encoding="utf-8") as log:
    try:
        done = subprocess.run(metadata["playwright_command"], cwd=APP, env=env,
            stdout=log, stderr=subprocess.STDOUT, timeout=840)
        code = done.returncode
        error = None
    except subprocess.TimeoutExpired:
        code = None
        error = "outer_wall_timeout"
metadata["environment_correction"] = {"reason": "Initial isolated config supplied grepInvert as a string, rejected before test execution.",
    "change": "Convert only isolated config grepInvert to RegExp; no application/test changes.",
    "playwright_exit_code": code, "error": error, "wall_seconds": round(time.monotonic() - started, 3)}
metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps(metadata["environment_correction"]))
