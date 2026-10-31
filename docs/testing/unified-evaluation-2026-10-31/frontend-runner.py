"""Run existing frontend fixtures in an isolated source copy and local port."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[2]
WEB = ROOT / "web"
APP = OUT / "frontend-app"
ART = OUT / "frontend-artifacts"
PORT = 28580
FILES = ["intent-recognition.spec.ts", "context-management.spec.ts", "research-process.spec.ts",
         "phase23-chat.spec.ts", "phase23-draft.spec.ts", "phase26-memory.spec.ts"]
EXCLUDED_TEST = "sync diagnostics show actual pending and degraded state; layout fits three viewport widths"
IGNORED = {"node_modules", ".next", ".git", "test-results", "playwright-report"}

def ignored(directory, names):
    return [name for name in names if name in IGNORED or name.startswith(".env") or name.endswith(".tsbuildinfo")]

def hashes():
    result = {}
    for path in WEB.rglob("*"):
        relative = path.relative_to(WEB)
        if any(part in IGNORED or part.startswith(".env") for part in relative.parts):
            continue
        if path.is_file() and path.suffix in {".ts", ".tsx", ".mjs", ".json", ".css"} and not path.name.endswith(".tsbuildinfo"):
            result["web/" + relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result

def main():
    started = time.monotonic()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", PORT))
    if APP.exists():
        raise RuntimeError("Dedicated source copy already exists; do not mix evaluations")
    metadata = {"started_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), "source_sha256_before": hashes(),
                "test_files": FILES, "excluded_test": EXCLUDED_TEST, "isolation": "source copy; API fixtures; dedicated port; no existing-server reuse",
                "port": PORT, "retries": 0, "workers": 1, "browser_channel": "msedge"}
    shutil.copytree(WEB, APP, ignore=ignored)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(APP / "node_modules"), str(WEB / "node_modules")],
                   check=True, capture_output=True, text=True)
    ART.mkdir(exist_ok=True)
    env = os.environ.copy()
    env.update({"PYTHONIOENCODING": "utf-8", "NEXT_TELEMETRY_DISABLED": "1", "API_PROXY_URL": "http://127.0.0.1:1",
                "PHASE23_BROWSER_CHANNEL": "msedge", "PHASE22_BROWSER_CHANNEL": "msedge", "PHASE26_BROWSER_CHANNEL": "msedge",
                "CONTEXT_BROWSER_CHANNEL": "msedge", "NEXT_DIST_DIR": ".next"})
    config = OUT / "frontend-playwright.config.cjs"
    test_module = str(WEB / "node_modules/@playwright/test")
    config.write_text("const { defineConfig, devices } = require(" + json.dumps(test_module) + ");\nmodule.exports = defineConfig(" + json.dumps({
        "testDir": str(APP / "e2e"), "testMatch": FILES, "grepInvert": EXCLUDED_TEST,
        "timeout": 30000, "globalTimeout": 600000, "workers": 1, "retries": 0,
        "outputDir": str(ART / "results"), "reporter": [["json", {"outputFile": str(OUT / "frontend-playwright.json")}], ["line"]],
        "use": {"baseURL": f"http://127.0.0.1:{PORT}", "trace": "retain-on-failure", "channel": "msedge"},
        "webServer": {"command": f"node node_modules/next/dist/bin/next dev -H 127.0.0.1 -p {PORT}",
                      "cwd": str(APP), "url": f"http://127.0.0.1:{PORT}", "reuseExistingServer": False, "timeout": 180000}
    }, ensure_ascii=False, indent=2) + ");\nmodule.exports.grepInvert = new RegExp(module.exports.grepInvert);\n", encoding="utf-8")
    tsc = ["node", str(APP / "node_modules/typescript/bin/tsc"), "--noEmit", "--incremental", "false"]
    playwright = ["node", str(APP / "node_modules/@playwright/test/cli.js"), "test", "--config", str(config)]
    metadata.update(tsc_command=tsc, playwright_command=playwright)
    versions = {"node": subprocess.check_output(["node", "--version"], text=True).strip()}
    for package in ("next", "react", "typescript", "@playwright/test"):
        versions[package] = json.loads((WEB / "node_modules" / package / "package.json").read_text(encoding="utf-8"))["version"]
    metadata["versions"] = versions
    (OUT / "frontend-metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (OUT / "frontend-tsc.log").open("x", encoding="utf-8") as log:
        result = subprocess.run(tsc, cwd=APP, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=180)
        metadata["tsc_exit_code"] = result.returncode
    with (OUT / "frontend-playwright.log").open("x", encoding="utf-8") as log:
        try:
            result = subprocess.run(playwright, cwd=APP, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=840)
            metadata["playwright_exit_code"] = result.returncode
        except subprocess.TimeoutExpired:
            metadata["playwright_error"] = "outer_wall_timeout"
    metadata.update(finished_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                    wall_seconds=round(time.monotonic() - started, 3), source_sha256_after=hashes())
    metadata["sources_unchanged"] = metadata["source_sha256_before"] == metadata["source_sha256_after"]
    (OUT / "frontend-metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: metadata.get(key) for key in ("tsc_exit_code", "playwright_exit_code", "playwright_error", "wall_seconds", "sources_unchanged")}))

if __name__ == "__main__":
    main()
