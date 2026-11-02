"""Summarize only new evidence; missing suites stay unverified, not passed."""
from __future__ import annotations

from datetime import datetime
import json
import math
from pathlib import Path
import statistics
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/testing/unified-repair-2026-11-02"


def read(name):
    path = OUT / name
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else None


def stats(values):
    values = sorted(value for value in values if isinstance(value, (int, float)))
    return {"n": len(values), "mean": statistics.mean(values) if values else None,
            "p50": statistics.median(values) if values else None,
            "p95": values[math.ceil(.95 * len(values)) - 1] if values else None,
            "method": "nearest-rank P95, descriptive small samples, not SLA"}


def usage(events):
    records = []
    for event in events:
        payload = event.get("payload", {})
        if event["type"] in {"intent.recognized", "intent.failed"}:
            records.extend(payload.get("usage", []))
        elif event["type"] in {"context.usage", "subtask.context.usage"}:
            if payload.get("outcome") == "failed":
                records.append(payload.get("usage", {}))
            else:
                value = payload.get("usage", {})
                # New Runtime emits one provider record; the historical Runtime
                # emitted cumulative category state with answer.last. Never sum
                # cumulative totals or drop the new direct event records.
                last = value if value.get("category") == "answer" else value.get("answer", {}).get("last")
                if last:
                    records.append(last)
    return {"observed_calls": len(records), "known_token_calls": sum(item.get("total_tokens") is not None for item in records),
            "known_total_tokens": sum(item.get("total_tokens") or 0 for item in records), "money_cost": None,
            "scope": "Router and answer-model usage only; excludes summaries, uninstrumented background extraction and embedding"}


def main():
    cases, cohorts = [], {}
    blocker = read("environment-tail-blocker.json")
    for profile in ("default20000", "configured500000", "configured500000-review2"):
        suite = read("live-" + profile + ".json")
        if suite is None:
            cohorts[profile] = {"status": "unverified_environment_blocked" if blocker else "not_run", "planned": 3 if profile == "default20000" else 18,
                                "reason": blocker if blocker else None}
            continue
        selected = []
        for record in suite["runs"]:
            row = record["run"]
            outcome = record.get("goal_evaluation", {})
            case = {"profile": profile, "case": record.get("case"), "repetition": record.get("repetition"),
                "run_id": row["id"], "status": row["status"], "delivered": row.get("delivered"),
                "goal_completed": outcome.get("goal_completed", False), "requirements": outcome.get("requirements", {}),
                "elapsed_seconds": record["elapsed_seconds"], "first_final_delta_ms": record.get("first_final_delta_ms"),
                "intent_revisions": record.get("intent_revisions"), "usage": usage(record.get("events", [])),
                "error_detail": row.get("state", {}).get("error_detail"), "error": row.get("error")}
            selected.append(case)
            cases.append(case)
        successful = [row for row in selected if row["goal_completed"]]
        unsuccessful = [row for row in selected if not row["goal_completed"]]
        planned = suite["planned_case_count"]
        cohorts[profile] = {"status": "observed", "planned": planned, "observed": len(selected),
            "goal_completed": len(successful), "goal_completion_rate_planned_denominator": len(successful) / planned,
            "completed_delivered": sum(row["status"] == "completed" and bool(row["delivered"]) for row in selected),
            "failed": sum(row["status"] == "failed" for row in selected),
            "waiting": sum(row["status"] in {"waiting_for_input", "waiting_for_approval"} for row in selected),
            "probe_failures": suite.get("probe_failures", []),
            "wall_success_only": stats([row["elapsed_seconds"] for row in successful]),
            "wall_unsuccessful_only": stats([row["elapsed_seconds"] for row in unsuccessful]),
            "first_delta_success_only": stats([row["first_final_delta_ms"] for row in successful]),
            "known_tokens_success_only": stats([row["usage"]["known_total_tokens"] for row in successful])}
    intent = read("intent-report.json")
    baseline = json.loads((ROOT / "docs/testing/unified-evaluation-2026-10-31/intent-report.json").read_text(encoding="utf-8"))
    result = {"generated_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), "cases": cases, "cohorts": cohorts,
        "intent_original80": {"baseline_metrics": baseline["metrics"], "current": intent,
            "label_policy": "Original scorer and 80 labels unchanged; now an exposed regression set"},
        "intent_new40": {"status": "pending_human_review", "formal_acceptance": "unverified", "manifest": read("intent-candidates40-manifest.json")},
        "branches": read("live-branches.json") or ({"status": "unverified_environment_blocked", "reason": blocker} if blocker else None),
        "environment_tail_blocker": blocker, "failure_causes": read("review2-failure-causes.json"),
        "memory_persistence": {"initial500000": read("memory-persistence-configured500000.json"),
            "review2": read("memory-persistence-configured500000-review2.json") or {"status": "unverified_environment_blocked" if blocker else "not_run"},
            "interpretation": "Memory case goal flags measure exact confirmation text; final cohort active durable memory requires the independent persistence probe, currently unverified if environment blocked"},
        "sandbox": read("sandbox-results.json"), "retrieval": read("retrieval-results.json"),
        "offline": read("offline-release-summary.json"),
        "frontend": {**(read("frontend-final-summary.json") or {}),
                     "browser_stats": (read("frontend-final-playwright.json") or {}).get("stats")},
        "initial_offline": read("offline-summary.json"), "initial_frontend": read("frontend-summary.json"),
        "limitations": {"all_model_calls": "unknown: usage events cover Router and answer calls; auxiliary summaries, background extraction and embeddings are not completely instrumented",
                        "money_cost": "unknown", "restriction_compliance": "See deterministic permission tests and branch evidence; incomplete business goals and unclassified internal errors are not counted as compliant budget termination"},
        "full_acceptance": "not_established", "reason": "Human-reviewed new40 gold and every required suite must be verified; no missing evidence is counted as passed",
        "money_cost": None, "cleanup": read("cleanup.json")}
    (OUT / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = ["| 预算 | 场景 | 次数 | 状态 | 目标达成 | 秒 | 已知token |", "|---|---|---:|---|---|---:|---:|"]
    for row in cases:
        lines.append(f"| {row['profile']} | {row['case']} | {row['repetition']} | {row['status']} | {row['goal_completed']} | {row['elapsed_seconds']} | {row['usage']['known_total_tokens']} |")
    (OUT / "case-table.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"cases": len(cases), "cohorts": {name: {key: value.get(key) for key in ("status", "planned", "observed", "goal_completed")} for name, value in cohorts.items()}, "full_acceptance": "not_established"}))


if __name__ == "__main__":
    main()
