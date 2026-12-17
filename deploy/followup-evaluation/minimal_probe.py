"""Only repaired ingestion and previously blocked experiment/writing paths."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/testing/minimal-retest-2026-11-03"
BASE = "http://127.0.0.1:28980"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(kind):
    if kind == "writing":
        source_path = Path(__file__).with_name("writing_chain_probe.py")
        source = source_path.read_text(encoding="utf-8")
        old_line = next(line for line in source.splitlines() if line.startswith("OUT="))
        source = source.replace(old_line, "OUT=Path(" + repr(str(OUT / "writing.json")) + ")")
        source = source.replace("127.0.0.1:28880", "127.0.0.1:28980")
        exec(compile(source, str(source_path), "exec"), {"__file__": str(source_path), "__name__": "__main__"})
        return
    old = load("minimal_old", ROOT / "deploy/unified-evaluation/live_probe.py")
    old.BASE, old.OUT = BASE, OUT
    target = OUT / ("live-" + kind + ".json")
    with target.open("x", encoding="utf-8") as handle:
        json.dump({"status": "initializing"}, handle)
    probe = old.Probe(kind)
    try:
        probe.setup()
        if kind == "ingestion":
            corpus = ROOT / "docs/testing/unified-followup-2026-11-02/public-corpus"
            manifest = json.loads((corpus / "corpus-manifest.json").read_text(encoding="utf-8"))
            probe.data["ingestion"] = []
            for entry in manifest["papers"]:
                if entry["id"] not in {"dpr", "mpnn"}:
                    continue
                data = (corpus / entry["file"]).read_bytes()
                assert hashlib.sha256(data).hexdigest() == entry["sha256"]
                started = time.monotonic()
                admission = probe.req("POST", "/papers/upload", files={"file": (entry["file"], data, "application/pdf")})
                item = {"key": entry["id"], "sha256": entry["sha256"], "admission": admission}
                probe.data["ingestion"].append(item)
                probe.save()
                while time.monotonic() - started < 1800:
                    paper = probe.req("GET", "/papers/" + admission["paper_id"])
                    item.update(paper=paper, elapsed_seconds=round(time.monotonic() - started, 2))
                    probe.save()
                    if paper["status"] in {"ready", "failed"}:
                        break
                    time.sleep(3)
                probe.check("ingestion:" + entry["id"], paper["status"] == "ready", status=paper["status"], seconds=item["elapsed_seconds"])
        elif kind == "experiment":
            baseline = json.loads((ROOT / "docs/testing/unified-repair-2026-11-02/live-configured500000-review2.json").read_text(encoding="utf-8"))
            case = next(case for case in baseline["planned_inputs"] if case[0] == "experiment")
            # Keep original fixed input and its project memory constraints.
            probe.memory()
            record = probe.run("experiment_repaired", case[1], material=case[2], timeout=900)
            followup = load("minimal_followup", Path(__file__).with_name("probe.py"))
            conditions = followup.goal_checks(record, "experimenter")
            output = record["run"].get("output") or {}
            summary = str(output.get("summary", ""))
            conditions["preserves_seed_and_memory_limit"] = "42" in summary and "8" in summary
            conditions["no_repeated_intent_recognition"] = len(record["intent_revisions"]) == 1
            record["goal_conditions"] = conditions
            probe.check("experiment_repaired:goal", all(conditions.values()), conditions=conditions)
        else:
            raise ValueError(kind)
        probe.data["status"] = "passed" if all(check["passed"] for check in probe.data["checks"]) else "not_passed"
    except Exception as exc:
        probe.data.update(status="not_passed", error=type(exc).__name__ + ": " + str(exc)[:1000])
    finally:
        probe.save()
        probe.client.close()
    print(json.dumps({"suite": kind, "status": probe.data["status"], "error": probe.data.get("error")}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
