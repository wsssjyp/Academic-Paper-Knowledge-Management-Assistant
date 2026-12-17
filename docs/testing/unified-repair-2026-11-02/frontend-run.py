"""Run browser fixture regression in an isolated source copy; preserve repo sources."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[2]
WEB = ROOT / "web"
LABEL = "frontend-final" if "--final" in sys.argv else "frontend"
# Keep the copy on the dependency drive: webpack cannot resolve a junction's
# cross-drive realpath (C: copy with D: Next installation).
COPY = Path(tempfile.mkdtemp(prefix="frontend-app-", dir=OUT))
PORT = 28780
FILES = ["context-management.spec.ts", "intent-recognition.spec.ts", "research-process.spec.ts",
         "phase23-chat.spec.ts", "phase23-draft.spec.ts", "phase26-memory.spec.ts", "chat-improvements.spec.ts"]

def hashes():
    return {str(p.relative_to(WEB)): hashlib.sha256(p.read_bytes()).hexdigest()
            for folder in ("app", "components", "lib", "e2e") for p in (WEB / folder).rglob("*") if p.is_file()}

before = hashes()
for p in WEB.iterdir():
    if p.name.startswith(".") or p.name in {"node_modules", "test-results", "playwright-report", "tsconfig.tsbuildinfo"}:
        continue
    if p.is_dir(): shutil.copytree(p, COPY / p.name)
    else: shutil.copy2(p, COPY / p.name)
subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(COPY / "node_modules"), str(WEB / "node_modules")],
               check=True, capture_output=True)
config = {"testDir": "./e2e", "testMatch": FILES, "workers": 1, "retries": 0, "timeout": 45000,
          "grepInvert": None, "outputDir": str(OUT / (LABEL + "-artifacts")),
          "use": {"baseURL": f"http://127.0.0.1:{PORT}", "channel": "msedge"},
          "webServer": {"command": f"node node_modules/next/dist/bin/next dev -H 127.0.0.1 -p {PORT}",
                        "url": f"http://127.0.0.1:{PORT}", "reuseExistingServer": False, "timeout": 180000},
          "reporter": [["json", {"outputFile": str(OUT / (LABEL + "-playwright.json"))}]]}
# Exclude the repository-level screenshot diagnostic; all business cases remain.
config.pop("grepInvert")
(COPY / "repair.config.cjs").write_text("module.exports={..." + json.dumps(config) +
    ",grepInvert:/diagnostic/};\n", encoding="utf-8")
env = os.environ.copy()
env.update(NEXT_DIST_DIR=".next-repair", API_PROXY_URL="http://127.0.0.1:1")
started = time.monotonic()
with (OUT / (LABEL + "-typescript.log")).open("x", encoding="utf-8") as log:
    ts = subprocess.run(["node", "node_modules/typescript/bin/tsc", "--noEmit", "--incremental", "false"],
                        cwd=COPY, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=120)
with (OUT / (LABEL + "-command.log")).open("x", encoding="utf-8") as log:
    pw = subprocess.run(["node", "node_modules/@playwright/test/cli.js", "test", "-c", "repair.config.cjs"],
                        cwd=COPY, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=600)
summary = {"typescript_exit_code": ts.returncode, "playwright_exit_code": pw.returncode,
           "wall_seconds": round(time.monotonic() - started, 3), "source_changed": before != hashes(),
           "source_sha256": before, "copy_path": str(COPY), "port": PORT,
           "scope": "Edge fixture API, not live backend end-to-end", "copy_retained": True,
           "junction_target": str(WEB / "node_modules")}
(OUT / (LABEL + "-summary.json")).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({k: v for k, v in summary.items() if k != "source_sha256"}, ensure_ascii=False))
