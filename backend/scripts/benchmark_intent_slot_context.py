"""Compare V7, expanded source slots, and expanded slots with context features."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from functools import partial
import json
from pathlib import Path
from random import Random
import re
import runpy
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.agent.intent import cpu, router
from app.agent.llm import build_router_model
from app.config import settings
from benchmark_intent_cascade import FIXTURES, local_metrics, score_run, write_jsonl
from benchmark_intent_contrasts import load_read_compare_data, validated_splits
from benchmark_intent_focus import expand_focus_holdout
from benchmark_intent_v7_live import measure_router
from train_intent_cpu import read_rows, train


POLICIES = ("v7", "slots", "slots_context")
SEED = 20261210
TESTING = BACKEND.parent / "docs/testing"
_SELECTION_CUE = re.compile(r"已选|所选|选中|选定|\b(?:selected|chosen)\b", re.I)
_MATERIAL_CUE = re.compile(r"材料|\bmaterials?\b", re.I)
_COUNT_CUES = (
    (3, re.compile(r"三\s*[篇份]|\b(?:three|3)\s+", re.I)),
    (2, re.compile(r"[两二2]\s*[篇份]|\b(?:two|2)\s+", re.I)),
    (1, re.compile(r"[一1]\s*[篇份]|\b(?:one|1)\s+|\b(?:paper|material)\b(?!.*\b(?:papers|materials|sources)\b)", re.I)),
)


def with_fixture_context(row: dict) -> dict:
    """Supply fictional UI state only where the old synthetic sentence mentions a selection."""
    if row.get("context") or not _SELECTION_CUE.search(row["text"]):
        return row
    text = row["text"]
    count = next((count for count, cue in _COUNT_CUES if cue.search(text)), 2)
    is_material = bool(_MATERIAL_CUE.search(text))
    return {**row, "context": {"selected_paper_ids": [] if is_material else [f"p{i}" for i in range(count)],
                               "selected_material_ids": [f"m{i}" for i in range(count)] if is_material else []}}


def load_data() -> tuple[list[dict], list[dict], list[dict]]:
    baseline, added, v7_holdout = load_read_compare_data()
    training = [*baseline, *added]
    fixture = runpy.run_path(str(FIXTURES / "cascade_slot_context_holdout.py"))
    holdout = expand_focus_holdout(fixture["HOLDOUT"])
    previous = [*training, *v7_holdout]
    for path in sorted(TESTING.glob("intent-cascade*/holdout.jsonl")):
        if not path.parent.name.startswith("intent-cascade-slot-context-"):
            previous.extend(read_rows(path))
    for path in sorted(TESTING.glob("intent-cascade*/validation.jsonl")):
        previous.extend(read_rows(path))
    validated_splits([], [], holdout, previous)
    return training, v7_holdout, holdout


def audit_v7_slots(samples: list[dict], artifact: Path) -> list[dict]:
    model = cpu.load_cpu_model(str(artifact))
    rows = []
    for sample in samples:
        text, context = sample["text"], sample["context"]
        if cpu.recognize_by_rule(text, context) or cpu.explicit_restrictions(text):
            continue
        candidate = model.classify(text)
        if not candidate or candidate[0] not in cpu._LOCAL_INTENTS:
            continue
        if cpu.recognize_by_cpu(text, context, str(artifact), expand_slots=False):
            continue
        decision = cpu.recognize_by_cpu(text, context, str(artifact))
        task = decision.tasks[0] if decision else None
        rows.append({"id": sample["id"], "text": text, "expected": sample["expected"]["intents"],
                     "local_eligible": sample["local_eligible"], "cpu_intent": candidate[0],
                     "expanded_decision": task.model_dump() if task else None})
    return rows


def summarize(samples: list[dict], rows: list[dict]) -> dict:
    local = local_metrics(samples, [{**row, "source": "fallback"} if row["source"] not in {"rule", "cpu"} else row
                                    for row in rows])
    score = score_run(samples, rows)
    accepted = [(sample, row) for sample, row in zip(samples, rows, strict=True) if row["source"] in {"rule", "cpu"}]
    local_score = score_run([s for s, _ in accepted], [r for _, r in accepted]) if accepted else None
    return {"local": local, "local_slot_count": local_score["slot_label_count"] if local_score else 0,
            "local_required_slot_accuracy": local_score["metrics"]["required_slot_accuracy"] if local_score else None,
            "router": score}


async def compare(samples, artifacts, output, concurrency):
    model_name = settings.intent_router_model or settings.chat_model
    model = build_router_model(model_name)
    gate = asyncio.Semaphore(concurrency)

    async def measure(sample):
        async with gate:
            return await measure_router(sample, model, model_name)

    with patch.object(settings, "intent_router_cpu_model_path", None), patch.object(router, "recognize_by_rule", return_value=None):
        warmup = await measure({"id": "slot-context-warmup", "text": "简单介绍一下异步 IO。"})
    if warmup["status"] != "recognized" or warmup["source"] != "model":
        raise RuntimeError(f"Live model warmup failed: {warmup['error']}")

    schedule = list(samples)
    Random(SEED).shuffle(schedule)
    predictions = {policy: {} for policy in POLICIES}
    blocks = []
    for index, start in enumerate(range(0, len(schedule), 12)):
        items = schedule[start:start + 12]
        offset = index % len(POLICIES)
        order = POLICIES[offset:] + POLICIES[:offset]
        blocks.append({"policy_order": order, "sample_ids": [item["id"] for item in items]})
        for policy in order:
            path = str(artifacts[policy])
            if cpu.load_cpu_model(path) is None:
                raise RuntimeError(f"Cannot load CPU weights for {policy}")
            with patch.object(settings, "intent_router_cpu_model_path", path), patch.object(
                router, "recognize_by_cpu", partial(cpu.recognize_by_cpu, expand_slots=policy != "v7"),
            ):
                rows = await asyncio.gather(*(measure(sample) for sample in items))
            predictions[policy].update((row["id"], row) for row in rows)
            write_jsonl(output / f"{policy}-predictions.jsonl", [predictions[policy][s["id"]] for s in samples
                                                               if s["id"] in predictions[policy]])
            print(f"{policy}: {len(predictions[policy])}/{len(samples)}", flush=True)
    metrics = {policy: summarize(samples, [rows[sample["id"]] for sample in samples])
               for policy, rows in predictions.items()}
    return {"model": model_name, "prompt_version": router.PROMPT_VERSION, "concurrency": concurrency,
            "seed": SEED, "blocks": blocks, "warmup_model_calls_excluded": warmup["attempts"], "policies": metrics}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--live", action="store_true")
    action.add_argument("--export-cpu", type=Path, help="Only train and export the context-aware artifact")
    parser.add_argument("--output", type=Path, help="New report directory for --live")
    parser.add_argument("--concurrency", type=int, default=4, choices=range(1, 9))
    args = parser.parse_args()
    if args.live and not args.output:
        parser.error("--live requires --output")
    training, v7_holdout, holdout = load_data()
    context_training = [with_fixture_context(row) for row in training]
    weights = train(context_training, include_context=True)
    if args.export_cpu:
        with args.export_cpu.open("x", encoding="utf-8") as stream:
            stream.write(weights.model_dump_json())
        return

    args.output.mkdir(parents=True, exist_ok=False)
    write_jsonl(args.output / "holdout.jsonl", holdout)
    with TemporaryDirectory(prefix="paper-intent-slot-context-") as working:
        original = Path(working) / "v7.json"
        contextual = Path(working) / "contextual.json"
        original.write_text(train(training).model_dump_json(), encoding="utf-8")
        contextual.write_text(weights.model_dump_json(), encoding="utf-8")
        review = audit_v7_slots(v7_holdout, original)
        write_jsonl(args.output / "v7-slot-failure-review.jsonl", review)
        summary = asyncio.run(compare(holdout, {"v7": original, "slots": original, "slots_context": contextual},
                                      args.output, args.concurrency))
    summary.update(training_count=len(training), context_columns=weights.context_columns,
                   training_rows_with_ui=sum(bool(row.get("context")) for row in context_training),
                   min_df=2, thresholds=[cpu.DOMAIN_THRESHOLD, cpu.INTENT_THRESHOLD, cpu.MARGIN_THRESHOLD],
                   holdout_counts=dict(Counter(s["local_eligible"] for s in holdout)))
    (args.output / "report.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
