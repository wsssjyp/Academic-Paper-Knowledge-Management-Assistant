"""Timestamp exact source hashes around real cohorts; never collect credentials."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/testing/unified-repair-2026-11-02"


def main():
    phase = sys.argv[1]
    if phase not in {"before", "main-before", "main-after", "review2-before", "review2-after", "after"}:
        raise SystemExit("Use before, main-before or after")
    files = list((ROOT / "backend/app").rglob("*.py")) + list((ROOT / "deploy/repair-evaluation").glob("*.py"))
    files += list((ROOT / "backend/app/agent/skills/managed_builtin").rglob("*.md"))
    values = {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(files)}
    result = {"observed_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), "phase": phase, "sha256": values,
              "scope": "Python application and new harness + builtin professional Skill text; no environment secret values"}
    if phase.endswith("after"):
        counterpart = "source-" + phase.removesuffix("after") + "before.json"
        baseline = OUT / counterpart if (OUT / counterpart).exists() else OUT / ("source-main-before.json" if (OUT / "source-main-before.json").exists() else "source-before.json")
        result["compared_to"] = baseline.name
        previous = json.loads(baseline.read_text(encoding="utf-8"))["sha256"]
        result["changed_since_before"] = [name for name in sorted(set(previous) | set(values)) if previous.get(name) != values.get(name)]
    path = OUT / f"source-{phase}.json"
    with path.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"phase": phase, "count": len(values), "changed": result.get("changed_since_before")}))


if __name__ == "__main__":
    main()
