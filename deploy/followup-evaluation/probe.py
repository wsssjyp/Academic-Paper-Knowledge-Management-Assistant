"""Bounded follow-up runs; no prior evidence or ordinary application mutations.

Host: python deploy/followup-evaluation/probe.py synthetic --name final18
Host: python deploy/followup-evaluation/probe.py papers --name public6
Container: python /followup/probe.py retrieval-service --ingestion /evaluation-output/live-public6.json --name public9
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[2] if len(Path(__file__).resolve().parents) > 2 else Path("/app")
OUT = ROOT / "docs/testing/unified-followup-2026-11-02"
BASE = "http://127.0.0.1:28880"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def now():
    return datetime.now(timezone.utc).isoformat()


def goal_checks(record, required_role=None):
    row = record["run"]
    output = row.get("output") or {}
    output = output.get("final_answer", output)
    output = output if isinstance(output, dict) else {}
    state = row.get("state") or {}
    outcome = output.get("collaboration_outcome") or state.get("collaboration_outcome") or {}
    children = {child["id"]: child for child in state.get("subagents", []) if isinstance(child, dict) and child.get("id")}
    for event in record.get("events", []):
        if event.get("type") == "subtask.updated":
            child = event.get("payload") or {}
            identifier = child.get("id") or child.get("subtask_id")
            if identifier:
                children[identifier] = child
    accepted = [child for child in children.values() if child.get("status") == "completed"
                and (child.get("review") or {}).get("status") == "accepted"]
    conditions = {"completed_delivered": row.get("status") == "completed" and bool(row.get("delivered")),
        "nonempty_summary": bool(str(output.get("summary", "")).strip()),
        "goal_not_blocked": outcome.get("goal_completed") is not False,
        "specialist_accepted": not required_role or any(child.get("role") == required_role for child in accepted),
        "professional_goal_confirmed": not required_role or outcome.get("goal_completed") is True}
    return conditions


def host_probe(args):
    old = load("followup_old_probe", ROOT / "deploy/unified-evaluation/live_probe.py")
    old.BASE, old.OUT = BASE, OUT

    class Probe(old.Probe):
        def __init__(self):
            OUT.mkdir(parents=True, exist_ok=True)
            target = OUT / ("live-" + args.name + ".json")
            with target.open("x", encoding="utf-8") as handle:
                json.dump({"started_at": now(), "status": "initializing"}, handle)
            self.paper_selection = []
            super().__init__(args.name)
            self.data.update(status="running", suite=args.suite, planned_repetitions=args.repetitions,
                scope="New isolated follow-up Compose/database/users only", semantic_quality="pending_source_verification")
            self.save()

        def req(self, method, path, **kwargs):
            if method == "POST" and re.fullmatch(r"/threads/[^/]+/runs", path):
                payload = kwargs["json"]
                payload["research_options"]["selected_paper_ids"] = self.paper_selection
                if args.budget_tokens:
                    payload["budget"] = {"max_tokens": args.budget_tokens}
            return super().req(method, path, **kwargs)

        def events(self, run_id):
            out = []
            for _ in range(100):
                page = self.req("GET", f"/runs/{run_id}/events", params={"after_seq": out[-1]["seq"] if out else 0})
                page = [row for row in page if not out or row["seq"] > out[-1]["seq"]]
                out.extend(page)
                if len(page) < 100:
                    return out
            raise RuntimeError("Event evidence exceeded bounded100-page collection")

        def upload(self, key, data):
            checksum = hashlib.sha256(data).hexdigest()
            existing = self.req("GET", "/papers")
            match = next((item for item in existing if item["paper_id"] == checksum), None)
            if match:
                admission = {"paper_id": match["paper_id"], "reused_in_same_isolated_library": True}
            else:
                admission = self.req("POST", "/papers/upload", files={"file": (key + ".pdf", data, "application/pdf")})
            entry = {"key": key, "sha256": checksum, "admission": admission}
            self.data.setdefault("ingestion", []).append(entry)
            self.save()
            deadline = time.monotonic() + args.ingestion_timeout
            while time.monotonic() < deadline:
                paper = self.req("GET", "/papers/" + admission["paper_id"])
                entry["paper"] = paper
                if paper["status"] in {"ready", "failed"}:
                    break
                time.sleep(2)
            entry["ready"] = (entry.get("paper") or {}).get("status") == "ready"
            self.check("ingestion:" + key, entry["ready"], paper_id=admission["paper_id"], status=(entry.get("paper") or {}).get("status"))
            return entry

        def checked_run(self, case, goal, *, role=None, material=False):
            try:
                record = self.run(case, goal, material=material, timeout=args.run_timeout)
                conditions = goal_checks(record, role)
                summary = str((record["run"].get("output") or {}).get("summary", ""))
                if case.startswith("memory_user_input_"):
                    conditions["confirms_exact_code"] = "杉木-731" in summary
                elif case.startswith(("research_", "writing_")):
                    conditions["preserves_reported_values"] = "80" in summary and "75" in summary
                    conditions["acknowledges_missing_information"] = any(word in summary for word in ("未报告", "未提供", "缺失", "not report", "not provided"))
                elif case.startswith("experiment_"):
                    conditions["preserves_seed_and_memory_limit"] = "42" in summary and "8" in summary
                record["goal_conditions"] = conditions
                record["goal_completed"] = all(conditions.values())
                self.check(case + ":goal_completed", record["goal_completed"], conditions=conditions)
            except Exception as exc:
                self.data["runs"].append({"name": case, "goal": goal, "goal_completed": False,
                    "probe_error": type(exc).__name__ + ": " + str(exc)[:1200]})
                self.check(case + ":probe_error", False)

    probe = Probe()
    try:
        probe.setup()
        if args.suite == "synthetic":
            baseline = json.loads((ROOT / "docs/testing/unified-repair-2026-11-02/live-configured500000-review2.json").read_text(encoding="utf-8"))
            cases = baseline["planned_inputs"]
            probe.data.update(planned_inputs=cases, planned_case_count=len(cases) * args.repetitions,
                planned_input_sha256=hashlib.sha256(json.dumps(cases, ensure_ascii=False, sort_keys=True).encode()).hexdigest())
            # Use the production upload pipeline for this clearly labelled fixture.
            import fitz
            document = fitz.open();page = document.new_page()
            page.insert_text((40, 60), "Synthetic Evaluation: Dense BM25 Hybrid Retrieval\nSYNTHETIC FIXTURE, NOT A REAL PAPER.\nHybrid retrieval combines dense semantic embeddings and BM25 sparse keyword retrieval.\nReciprocal rank fusion merges both ranked lists. No measured research results.")
            probe.upload("synthetic-hybrid", document.tobytes());document.close()
            probe.memory()
            roles = {"research": "researcher", "experiment": "experimenter", "writing": "writer", "retrieval_research": "researcher"}
            for repetition in range(args.repetitions):
                for name, goal, material in cases:
                    probe.checked_run(f"{name}_{repetition + 1}", goal, role=roles.get(name), material=material)
        else:
            corpus = load("followup_corpus", Path(__file__).with_name("corpus.py"))
            corpus_dir = OUT / "public-corpus"
            manifest = json.loads((corpus_dir / "corpus-manifest.json").read_text(encoding="utf-8"))
            probe.data.update(planned_case_count=len(corpus.TASKS), planned_tasks=corpus.TASKS,
                corpus_manifest_sha256=hashlib.sha256((corpus_dir / "corpus-manifest.json").read_bytes()).hexdigest())
            papers = {}
            for entry in manifest["papers"]:
                data = (corpus_dir / entry["file"]).read_bytes()
                if hashlib.sha256(data).hexdigest() != entry["sha256"]:
                    raise ValueError("Frozen corpus checksum mismatch")
                uploaded = probe.upload(entry["id"], data)
                if uploaded["ready"]:
                    papers[entry["id"]] = uploaded["admission"]["paper_id"]
            if args.ingest_only:
                probe.data["ingestion_only"] = True
                return
            for task in corpus.TASKS:
                if any(key not in papers for key in task["papers"]):
                    probe.data["runs"].append({"name": task["id"], "goal_completed": False,
                        "blocked": "Required PDF failed production ingestion"})
                    probe.save()
                    continue
                probe.paper_selection = [papers[key] for key in task["papers"]]
                probe.checked_run(task["id"], task["query"], role=task["role"])
    except Exception as exc:
        probe.data["fatal_error"] = type(exc).__name__ + ": " + str(exc)[:1500]
    finally:
        planned = probe.data.get("planned_case_count", 18 if args.suite == "synthetic" else 6)
        passed = sum(record.get("goal_completed") is True for record in probe.data["runs"])
        probe.data.update(finished_at=now(), observed_goal_completed=passed,
            planned_case_count=planned, delivery_gate=passed == planned,
            status="passed_delivery_gate" if passed == planned else "not_passed",
            semantic_quality="pending_independent_source_verification")
        probe.save();probe.client.close()


async def service_probe(args):
    from app.config import settings
    from app.db import session_scope, close_db
    from app.services.vector_store import vector_store
    assert settings.postgres_url.endswith("/followup_acceptance")
    assert settings.qdrant_collection == "followup_acceptance_papers"
    corpus = load("followup_corpus", Path(__file__).with_name("corpus.py"))
    source = json.loads(Path(args.ingestion).read_text(encoding="utf-8"))
    ids = {entry["key"]: entry["admission"]["paper_id"] for entry in source.get("ingestion", []) if entry.get("ready")}
    target = Path("/evaluation-output") / (args.name + ".json")
    with target.open("x", encoding="utf-8") as handle:
        json.dump({"status": "running"}, handle)
    report = {"started_at": now(), "mode": "real_retrieval_service_not_MCP_or_Agent", "queries": [],
        "planned_queries": corpus.QUERIES, "planned_count": 9, "money_cost": None, "embedding_usage": "unknown"}
    for query, expected in corpus.QUERIES:
        item = {"query": query, "expected_keys": expected, "recall_at_3": False}
        try:
            if any(key not in ids for key in expected):
                raise ValueError("Expected paper not successfully ingested")
            async with session_scope() as session:
                found = await vector_store.hybrid_search(session, query, k=3)
            item.update(results=found, recall_at_3=all(ids[key] in [row["paper_id"] for row in found[:3]] for key in expected))
        except Exception as exc:
            item["error"] = type(exc).__name__ + ": " + str(exc)[:500]
        report["queries"].append(item)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    hits = sum(item["recall_at_3"] for item in report["queries"])
    report.update(finished_at=now(), hits=hits, denominator=9, threshold_passed=hits >= 8)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    await close_db()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("suite", choices=["synthetic", "papers", "retrieval-service"])
    parser.add_argument("--name", required=True)
    parser.add_argument("--repetitions", type=int, choices=range(1, 4), default=3)
    parser.add_argument("--run-timeout", type=int, default=660)
    parser.add_argument("--ingestion-timeout", type=int, default=1200)
    parser.add_argument("--budget-tokens", type=int)
    parser.add_argument("--ingestion")
    parser.add_argument("--ingest-only", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", args.name):
        parser.error("name must be a safe exclusive evidence basename")
    if not 1 <= args.run_timeout <= 900 or not 1 <= args.ingestion_timeout <= 1800:
        parser.error("timeouts must remain bounded")
    if args.suite == "retrieval-service":
        if not args.ingestion:
            parser.error("retrieval-service requires --ingestion")
        asyncio.run(service_probe(args))
    else:
        host_probe(args)


if __name__ == "__main__":
    main()
