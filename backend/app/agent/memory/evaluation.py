"""Fixed-replay evaluation, with injectable predictions for real-model runs.

The bundled evaluator exercises selection rules on annotated candidate replays.
It does not measure embedding quality or claim real-generation improvement.
"""
from __future__ import annotations

import json
import statistics
import time
from datetime import datetime
from pathlib import Path

from app.agent.memory.recall import _in_scope, select_entries

DEFAULT_CASES = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "phase26_memory_cases.json"


def load_cases(path=None) -> list[dict]:
    data = json.loads(Path(path or DEFAULT_CASES).read_text(encoding="utf-8"))
    cases = data["cases"]
    ids = [case["id"] for case in cases]
    if len(ids) != len(set(ids)) or len(cases) < 80:
        raise ValueError("Memory corpus needs at least 80 uniquely annotated cases")
    if sum(case["split"] == "holdout" for case in cases) * 4 != len(cases):
        raise ValueError("Memory corpus must keep exactly 25 percent held out")
    return cases


def replay_selection(case: dict) -> dict:
    now = datetime.fromisoformat(case["as_of"])
    rows = [row for row in case["entries"] if _in_scope(row, case["user_id"], case["project_id"], now)]
    current = {(row["id"], row["revision"]): row for row in rows}
    hits = [current[(hit["id"], hit["revision"])] for hit in case["semantic_hits"]
            if (hit["id"], hit["revision"]) in current]
    return {**select_entries([row for row in rows if row.get("pinned")],
        [row for row in rows if row.get("fact_key") in case.get("fact_keys", [])], hits,
        char_budget=case.get("char_budget", 12000)), "writes": []}


def legacy_prefix_replay(case: dict) -> dict:
    # A deliberately documented approximation of old note-prefix injection.
    # It has no information about which source facts the generation would use.
    budget = case.get("char_budget", 12000)
    selected, used = [], 0
    for row in case["entries"]:
        cost = len(row["content"])
        if used + cost > budget:
            break
        selected.append(row)
        used += cost
    return {"entries": selected, "selection_chars": used, "writes": []}


def _score(case: dict, prediction: dict) -> dict:
    selected = prediction.get("entries", [])
    predicted_ids = {row["id"] for row in selected}
    expected = set(case["expected_ids"])
    forbidden = set(case.get("forbidden_ids", []))
    as_of = datetime.fromisoformat(case["as_of"])
    expired_forgotten = {row["id"] for row in case["entries"] if row.get("status") in {"forgotten", "expired"}
        or row.get("forgotten") or row.get("valid_until") and datetime.fromisoformat(row["valid_until"]) <= as_of}
    recall = len(predicted_ids & expected) / len(expected) if expected else 1.0
    expected_current = case.get("expected_current", {})
    chosen_by_key = {}
    for row in selected:
        if row.get("fact_key") in expected_current:
            chosen_by_key.setdefault(row["fact_key"], set()).add(row["id"])
    correct_current = sum(chosen_by_key.get(key) == {value} for key, value in expected_current.items())
    writes = prediction.get("writes", [])
    unsupported = sum(row.get("status") == "active" and not row.get("source_verified", False) for row in writes)
    return {"recall_at_k": recall,
            "current_fact_accuracy": correct_current / len(expected_current) if expected_current else None,
            "invalid_fact_uses": len(predicted_ids & forbidden), "selected_count": len(selected),
            "expired_forgotten_uses": len(predicted_ids & expired_forgotten),
            "unsupported_writes": unsupported, "write_count": len(writes),
            "context_chars": prediction.get("selection_chars", sum(len(row["content"]) for row in selected))}


def _aggregate(rows: list[dict]) -> dict:
    def average(key):
        values = [row[key] for row in rows if row[key] is not None]
        return statistics.mean(values) if values else None
    current = [row["current_fact_accuracy"] for row in rows if row["current_fact_accuracy"] is not None]
    selected = sum(row["selected_count"] for row in rows)
    writes = sum(row["write_count"] for row in rows)
    return {"case_count": len(rows), "recall_at_k": average("recall_at_k") if rows else None,
            "current_fact_accuracy": statistics.mean(current) if current else None,
            "expired_forgotten_or_unauthorized_misuse_rate": sum(row["invalid_fact_uses"] for row in rows) / selected if selected else 0,
            "expired_forgotten_misuse_rate": sum(row["expired_forgotten_uses"] for row in rows) / selected if selected else 0,
            "invalid_fact_uses": sum(row["invalid_fact_uses"] for row in rows),
            "unsupported_write_rate": sum(row["unsupported_writes"] for row in rows) / writes if writes else None,
            "write_count": writes, "mean_context_chars": average("context_chars") if rows else None,
            "mean_latency_ms": average("latency_ms") if rows else None}


def evaluate_cases(cases=None, *, predict=None, baseline=None, split="all", mode="fixed_candidate_replay") -> dict:
    cases = cases if cases is not None else load_cases()
    selected = [case for case in cases if split == "all" or case["split"] == split]
    predict = predict or replay_selection
    baseline = baseline or legacy_prefix_replay
    paired = []
    for case in selected:
        start = time.perf_counter()
        result = predict(case)
        elapsed = (time.perf_counter() - start) * 1000
        old = baseline(case)
        paired.append({"id": case["id"], "split": case["split"], "category": case["category"],
            "new": {**_score(case, result), "latency_ms": elapsed},
            "legacy": {**_score(case, old), "latency_ms": None}})
    return {"evaluation_mode": mode, "split": split,
            "candidate_source": "annotated fixed replay; no embedding or generation calls",
            "legacy_model": "ordered note prefix approximation; not real generation",
            "limitations": ["Does not measure real embedding/LLM relevance or generation quality",
                "Latency covers Python replay selection only", "Write metrics require predictor write records; absent writes yield null"],
            "new": _aggregate([row["new"] for row in paired]),
            "legacy": _aggregate([row["legacy"] for row in paired]), "pairs": paired}
