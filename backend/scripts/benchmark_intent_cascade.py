"""Run the grouped intent benchmark. Only --live calls the configured LLM."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from itertools import product
import json
from math import ceil
from pathlib import Path
import runpy
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from types import ModuleType
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.agent.intent import cpu, router
from app.agent.llm import build_router_model
from app.config import settings
from evaluate_intent_router import evaluate, roles_and_kind
from predict_intent_router import CaptureRuntime, sample_state
from train_intent_cpu import train


DEFAULT_THRESHOLDS = (cpu.DOMAIN_THRESHOLD, cpu.INTENT_THRESHOLD, cpu.MARGIN_THRESHOLD)
FIXTURES = BACKEND / "tests/fixtures/intent_router"


def expand(groups: list[dict], split: str) -> list[dict]:
    rows = []
    for group in groups:
        for variant, example in enumerate(group["texts"], 1):
            text, query = (example, None) if isinstance(example, str) else example
            roles, kind = roles_and_kind(group["intents"])
            expected = {"intents": group["intents"], "required_roles": roles, "task_kind": kind,
                        "needs_clarification": group["clarify"], "forbidden_actions": group["forbidden"],
                        "dependencies": group["dependencies"], "slots": [
                            {"task_index": index, "values": {key: query if value == "{q}" else value
                                                           for key, value in values.items()}}
                            for index, values in group["slots"].items()]}
            if group["relation"]:
                expected["relation"] = group["relation"]
            rows.append({"id": f"{split}-{group['batch']}-{variant:02}", "split": split, "batch_id": group["batch"],
                         "text": text, "context": group["context"], "local_eligible": group["local"], "expected": expected})
    return rows


def load_dataset(dataset: str = "v1") -> tuple[list[dict], list[dict], list[dict]]:
    filename = "cascade_groups.py" if dataset == "v1" else "cascade_groups_v2.py"
    data = runpy.run_path(str(FIXTURES / filename))
    train_sets = (("original", data["TOPICS"], data["TRAIN"]),) if dataset == "v1" else data["TRAIN_SETS"]
    training = []
    for language, topics, labels in train_sets:
        for intent, templates in labels.items():
            for index, template in enumerate(templates, 1):
                prefix = "train" if dataset == "v1" else f"train-{language}"
                batch = f"{prefix}-{intent}-{index}"
                for variant, topic in enumerate(topics, 1):
                    training.append({"id": f"{batch}-{variant:02}", "split": "train", "batch_id": batch,
                                     "text": template.format(q=topic), "expected": {"intents": [intent]}})
    validation = expand(data["VALIDATION"], "validation")
    holdout = expand(data["HOLDOUT"], "holdout")
    if dataset == "v3":
        review = runpy.run_path(str(FIXTURES / "cascade_review_v3.py"))
        for family, intents, route, texts in review["TRAINING"]:
            batch = f"train-review-{family}"
            for index, text in enumerate(texts, 1):
                row = {"id": f"{batch}-{index:02}", "split": "train", "batch_id": batch,
                       "text": text, "expected": {"intents": list(intents)}}
                if route:
                    row["cpu_training_route"] = route
                training.append(row)
        remaining = dict(review["REVIEWS"])
        for row in holdout:
            if correction := remaining.pop(row["id"], None):
                row["expected"].update(correction["expected"])
                row["gold_review"] = correction["reason"]
        if remaining:
            raise ValueError(f"Reviewed sample IDs were not found: {sorted(remaining)}")
    seen: dict[tuple[str, str], str] = {}
    for row in [*training, *validation, *holdout]:
        batch = ("family", row["batch_id"])
        if seen.setdefault(batch, row["split"]) != row["split"]:
            raise ValueError(f"Template family crosses splits: {row['batch_id']}")
        key = ("text", cpu.normalize_text(row["text"]).rstrip(".!。?~").rstrip())
        if key in seen:
            raise ValueError(f"Duplicate normalized sample: {row['id']} and {seen[key]}")
        seen[key] = row["id"]
    return training, validation, holdout


def local_prediction(sample: dict, artifact: Path, engine: ModuleType) -> dict:
    state = sample_state(sample)
    start = perf_counter_ns()
    payload = router.build_input(state, char_budget=16000)
    text = router._standalone_text(payload, has_attachments=False)
    options = payload["research_options"]
    decision = engine.recognize_by_rule(text, options) if text else None
    source = "rule" if decision else "fallback"
    if decision is None and text:
        decision = engine.recognize_by_cpu(text, options, str(artifact))
        if decision is not None:
            source = "cpu"
    if decision is not None:
        decision = router.validate_context(decision, payload)
    elapsed_ms = (perf_counter_ns() - start) / 1_000_000
    return {"id": sample["id"], "decision": decision.model_dump(mode="json") if decision else None,
            "source": source, "elapsed_ms": elapsed_ms, "usage": {"total_tokens": 0}}


def probe_local(samples: list[dict], artifact: Path, thresholds: tuple[float, float, float],
                repeats: int = 1, *, engine: ModuleType = cpu) -> list[dict]:
    engine.load_cpu_model(str(artifact))
    with patch.multiple(engine, DOMAIN_THRESHOLD=thresholds[0], INTENT_THRESHOLD=thresholds[1], MARGIN_THRESHOLD=thresholds[2]):
        predictions = []
        for sample in samples:
            trials = [local_prediction(sample, artifact, engine) for _ in range(repeats)]
            predictions.append({**trials[0], "elapsed_ms": median(row["elapsed_ms"] for row in trials)})
        return predictions


def local_metrics(samples: list[dict], predictions: list[dict]) -> dict:
    accepted = [(s, p) for s, p in zip(samples, predictions, strict=True) if p["source"] != "fallback"]
    accepted_samples = [s for s, _ in accepted]
    accepted_predictions = [p for _, p in accepted]
    score = evaluate(accepted_samples, accepted_predictions)
    mismatches = sorted({row["id"] for row in score["failures"]} | {s["id"] for s, _ in accepted if not s["local_eligible"]})
    counts = Counter(row["source"] for row in predictions)
    out_of_scope = sum(not s["local_eligible"] for s, _ in accepted)
    ineligible = sum(not s["local_eligible"] for s in samples)
    timings = {source: {"p50": percentile(values, 0.50), "p95": percentile(values, 0.95)}
               for source in sorted(counts)
               if (values := [p["elapsed_ms"] for p in predictions if p["source"] == source])}
    return {"counts": dict(counts), "coverage": len(accepted) / len(samples), "accepted_mismatches": mismatches,
            "false_acceptance_rate": len(mismatches) / len(accepted) if accepted else None,
            "out_of_scope_accepted": out_of_scope, "out_of_scope_rate": out_of_scope / ineligible if ineligible else None,
            "eligible_missed": len(samples) - ineligible - sum(s["local_eligible"] for s, _ in accepted),
            "cpu_accepts": counts["cpu"], "accepted_task_role_accuracy": score["metrics"]["task_role_accuracy"],
            "path_latency_ms": timings}


def calibrate(samples: list[dict], artifact: Path) -> tuple[tuple[float, float, float], dict]:
    model = cpu.load_cpu_model(str(artifact))
    probabilities = []
    for sample in samples:
        if not sample["local_eligible"]:
            features = model._features(cpu.normalize_text(sample["text"]))
            probabilities.append(model.domains.predict(features)[0][1] if features else 0)
    seed = percentile(probabilities, 0.97)
    grid = [(d, i, m) for d, i, m in product(sorted({0.40, 0.50, 0.55, 0.65, seed}),
                                           (0.30, 0.40, 0.50, 0.60), (0.06, 0.12, 0.18))]
    selected = DEFAULT_THRESHOLDS
    default = local_metrics(samples, probe_local(samples, artifact, selected))
    best = default
    def rank(result):
        return -len(result["accepted_mismatches"]), result["cpu_accepts"]

    for candidate in grid:
        metrics = local_metrics(samples, probe_local(samples, artifact, candidate))
        if rank(metrics) > rank(best):
            selected, best = candidate, metrics
    return selected, {"off_lane_samples": len(probabilities), "off_lane_domain_p97": seed, "grid_size": len(grid),
                      "default_thresholds": DEFAULT_THRESHOLDS, "selected_thresholds": selected,
                      "validation_default": default, "validation_selected": best}


async def model_predictions(samples: list[dict], concurrency: int) -> list[dict]:
    model_name = settings.intent_router_model or settings.chat_model
    model = build_router_model(model_name)
    limit = asyncio.Semaphore(concurrency)

    async def predict(sample):
        async with limit:
            state = sample_state(sample, model=model_name)
            started = perf_counter_ns()
            result = (await router.recognize(CaptureRuntime(model), state))["intent_state"]
            tokens = [record.get("total_tokens") for record in result["usage"]]
            return {"id": sample["id"], "source": "model", "decision": result["decision"], "error": result["error"],
                    "model": model_name, "attempts": result["attempts"], "elapsed_ms": (perf_counter_ns() - started) / 1_000_000,
                    "usage": {"total_tokens": sum(tokens) if tokens and all(isinstance(n, int) for n in tokens) else None}}

    with patch.object(router, "recognize_by_rule", return_value=None), patch.object(router, "recognize_by_cpu", return_value=None):
        warmup = await predict({"id": "warmup", "text": "请解释深度学习里的权重衰减。"})
        if warmup["error"]:
            raise RuntimeError(f"Provider warm-up failed: {warmup['error']}")
        tasks = [asyncio.create_task(predict(sample)) for sample in samples]
        results = {}
        for task in asyncio.as_completed(tasks):
            row = await task
            results[row["id"]] = row
            if len(results) % 10 == 0:
                print(f"LLM benchmark {len(results)}/{len(samples)}", flush=True)
    return [results[sample["id"]] for sample in samples]


def percentile(values, fraction):
    return sorted(values)[ceil(fraction * len(values)) - 1] if values else None


def score_run(samples: list[dict], predictions: list[dict]) -> dict:
    out = evaluate(samples, predictions)
    intents = sorted({intent for sample in samples for intent in sample["expected"]["intents"]})
    per_intent = {}
    for intent in intents:
        expected = [intent in s["expected"]["intents"] for s in samples]
        predicted = [any(t["intent"] == intent for t in (p["decision"] or {}).get("tasks", [])) for p in predictions]
        tp = sum(a and b for a, b in zip(expected, predicted, strict=True))
        per_intent[intent] = {"support": sum(expected), "f1": 2 * tp / (sum(expected) + sum(predicted))}
    out["per_intent"] = per_intent
    out["macro_f1"] = sum(row["f1"] for row in per_intent.values()) / len(per_intent)
    out["latency_ms"]["p50"] = percentile([p["elapsed_ms"] for p in predictions], 0.50)
    out["provider_calls"] = sum(row.get("attempts", 0) for row in predictions)
    out["paths"] = dict(Counter(row["source"] for row in predictions))
    return out


def replay(local: list[dict], remote: list[dict]) -> list[dict]:
    return [{**right, "elapsed_ms": left["elapsed_ms"] + right["elapsed_ms"]} if left["source"] == "fallback" else left
            for left, right in zip(local, remote, strict=True)]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def recorded_predictions(directory: Path, samples: list[dict]) -> tuple[list[dict], list[dict]]:
    from train_intent_cpu import read_rows

    def inputs(rows):
        return [(row["id"], row["text"], row.get("context", {})) for row in rows]

    if inputs(read_rows(directory / "holdout.jsonl")) != inputs(samples):
        raise ValueError("Recorded model inputs differ from the requested holdout")
    remote, local = (read_rows(directory / name) for name in ("model-predictions.jsonl", "local-default.jsonl"))
    expected_ids = [row["id"] for row in samples]
    if any([row["id"] for row in predictions] != expected_ids for predictions in (remote, local)):
        raise ValueError("Recorded prediction IDs differ from the requested holdout")
    return remote, local


def load_baseline_engine(ref: str) -> ModuleType:
    """Run the previous checked-in local rules in process for a paired comparison."""
    module = ModuleType("_baseline_intent_cpu")
    source = subprocess.check_output(["git", "show", f"{ref}:backend/app/agent/intent/cpu.py"], cwd=BACKEND.parent)
    with patch.dict(sys.modules, {module.__name__: module}):
        exec(compile(source, f"{ref}:cpu.py", "exec"), module.__dict__)
    return module


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New output directory")
    provider = parser.add_mutually_exclusive_group()
    provider.add_argument("--live", action="store_true", help="Measure the real provider")
    provider.add_argument("--recorded-model", type=Path, metavar="RESULT_DIR",
                          help="Rescore a previous run with the same texts, context and order")
    parser.add_argument("--concurrency", default=4, type=int, choices=range(1, 9))
    parser.add_argument("--dataset", choices=("v1", "v2", "v3"), default="v1")
    parser.add_argument("--compare-baseline", action="store_true", help="Compare to commit 31679ca and its 660 training requests")
    parser.add_argument("--export-cpu", action="store_true", help="Save the trained CPU JSON in the new output directory")
    args = parser.parse_args()
    training, validation, holdout = load_dataset(args.dataset)
    recorded = recorded_predictions(args.recorded_model, holdout) if args.recorded_model else None
    args.output.mkdir(parents=True, exist_ok=False)
    write_jsonl(args.output / "validation.jsonl", validation)
    write_jsonl(args.output / "holdout.jsonl", holdout)
    report = {"splits": {key: {"rows": len(rows), "groups": len({r["batch_id"] for r in rows})}
                         for key, rows in (("train", training), ("validation", validation), ("holdout", holdout))},
              "live": args.live, "concurrency": args.concurrency, "latency_method": "local median of 15 per request; paired replay adds local probe to measured full-LLM fallback"}
    report["dataset"] = args.dataset
    if recorded is not None:
        report["recorded_model_source"] = args.recorded_model.as_posix()
    if args.dataset == "v3":
        report["holdout_scope"] = "reviewed v2 regression; the same requests informed targeted training"
        report["reviewed_labels"] = {row["id"]: row["gold_review"] for row in holdout if "gold_review" in row}
    with TemporaryDirectory(prefix="paper-cascade-benchmark-") as directory:
        artifact = Path(directory) / "cpu.json"
        artifact.write_text(train(training).model_dump_json(), encoding="utf-8")
        if args.export_cpu:
            (args.output / "intent-cpu.json").write_bytes(artifact.read_bytes())
        selected, report["calibration"] = calibrate(validation, artifact)
        default = probe_local(holdout, artifact, DEFAULT_THRESHOLDS, repeats=15)
        calibrated = probe_local(holdout, artifact, selected, repeats=15)
        report["holdout_local"] = {"default": local_metrics(holdout, default), "calibrated": local_metrics(holdout, calibrated)}
        if args.compare_baseline:
            baseline_ref = "31679ca"
            baseline_training, _, _ = load_dataset("v1")
            baseline_artifact = Path(directory) / "baseline.json"
            baseline_artifact.write_text(train(baseline_training).model_dump_json(), encoding="utf-8")
            baseline_engine = load_baseline_engine(baseline_ref)
            baseline_thresholds = (baseline_engine.DOMAIN_THRESHOLD, baseline_engine.INTENT_THRESHOLD,
                                   baseline_engine.MARGIN_THRESHOLD)
            baseline = probe_local(holdout, baseline_artifact, baseline_thresholds, repeats=15, engine=baseline_engine)
            report["baseline"] = {"revision": baseline_ref, "training_count": len(baseline_training)}
            report["holdout_local"]["previous"] = local_metrics(holdout, baseline)
            write_jsonl(args.output / "local-previous.jsonl", baseline)
        print(json.dumps({"calibration": report["calibration"], "holdout_local": report["holdout_local"]}, ensure_ascii=False), flush=True)
        write_jsonl(args.output / "local-default.jsonl", default)
        write_jsonl(args.output / "local-calibrated.jsonl", calibrated)
        (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if args.live or recorded is not None:
            if args.live:
                remote = asyncio.run(model_predictions(holdout, args.concurrency))
                write_jsonl(args.output / "model-predictions.jsonl", remote)
            else:
                remote, previous_local = recorded
            report["holdout"] = {"llm_only": score_run(holdout, remote),
                                 "cascade_default": score_run(holdout, replay(default, remote)),
                                 "cascade_calibrated": score_run(holdout, replay(calibrated, remote))}
            if recorded is not None:
                report["holdout_local"]["recorded"] = local_metrics(holdout, previous_local)
                report["holdout"]["cascade_recorded"] = score_run(holdout, replay(previous_local, remote))
            if args.compare_baseline:
                report["holdout"]["cascade_previous"] = score_run(holdout, replay(baseline, remote))
    (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
