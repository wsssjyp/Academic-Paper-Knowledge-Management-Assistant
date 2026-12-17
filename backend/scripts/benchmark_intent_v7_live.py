"""Measure both V7 Router policies with separate, real provider calls."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import ExitStack
import json
from functools import partial
from pathlib import Path
from random import Random
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.agent.intent import cpu, router
from app.agent.llm import build_router_model
from app.config import settings
from benchmark_intent_cascade import score_run, write_jsonl
from benchmark_intent_contrasts import load_read_compare_data
from predict_intent_router import CaptureRuntime, sample_state
from train_intent_cpu import read_rows, train


HOLDOUT = BACKEND.parent / "docs/testing/intent-cascade-read-compare-v7-2026-12-10/holdout.jsonl"
SEED = 20261210
BLOCK_SIZE = 20


async def measure_router(sample, model, model_name):
    state = sample_state(sample, model=model_name)
    runtime = CaptureRuntime(model)
    started = perf_counter_ns()
    intent = (await router.recognize(runtime, state))["intent_state"]
    elapsed_ms = (perf_counter_ns() - started) / 1_000_000
    tokens = [record.get("total_tokens") for record in intent["usage"]]
    total_tokens = (sum(tokens) if tokens and all(isinstance(token, int) for token in tokens)
                    else 0 if not intent["attempts"] else None)
    return {"id": sample["id"], "decision": intent["decision"], "error": intent["error"],
            "source": intent["recognition_source"], "status": intent["status"], "attempts": intent["attempts"],
            "elapsed_ms": elapsed_ms, "usage": {"total_tokens": total_tokens},
            "validation_failures": intent["validation_failures"]}


async def compare(samples: list[dict], artifact: Path, output: Path, concurrency: int) -> dict:
    model_name = settings.intent_router_model or settings.chat_model
    model = build_router_model(model_name)
    gate = asyncio.Semaphore(concurrency)

    async def measure(sample):
        async with gate:
            return await measure_router(sample, model, model_name)

    async def block(policy, items):
        with ExitStack() as stack:
            stack.enter_context(patch.object(settings, "intent_router_cpu_model_path",
                                             str(artifact) if policy == "cascade" else None))
            stack.enter_context(patch.object(router, "recognize_by_cpu", partial(cpu.recognize_by_cpu, expand_slots=False)))
            if policy == "llm_only":
                stack.enter_context(patch.object(router, "recognize_by_rule", return_value=None))
            results = await asyncio.gather(*(measure(item) for item in items))
        return results

    if cpu.load_cpu_model(str(artifact)) is None:
        raise RuntimeError("V7 CPU model could not be loaded")
    warmup, = await block("llm_only", [{"id": "warmup-model", "text": "解释一下模型训练中的梯度累积。"}])
    if warmup["status"] != "recognized" or warmup["source"] != "model":
        raise RuntimeError(f"Model warm-up failed: {warmup['error']}")
    warm_rule, = await block("cascade", [{"id": "warmup-rule", "text": "你好！"}])
    if warm_rule["status"] != "recognized" or warm_rule["source"] != "rule":
        raise RuntimeError(f"Rule warm-up failed: {warm_rule['error']}")

    schedule = list(samples)
    Random(SEED).shuffle(schedule)
    predictions = {"cascade": {}, "llm_only": {}}
    blocks = []
    for start in range(0, len(schedule), BLOCK_SIZE):
        items = schedule[start:start + BLOCK_SIZE]
        policies = ("cascade", "llm_only") if start // BLOCK_SIZE % 2 == 0 else ("llm_only", "cascade")
        blocks.append({"sample_ids": [sample["id"] for sample in items], "policy_order": list(policies)})
        for policy in policies:
            rows = await block(policy, items)
            predictions[policy].update((row["id"], row) for row in rows)
            write_jsonl(output / f"{policy}-predictions.jsonl",
                        [predictions[policy][sample["id"]] for sample in samples if sample["id"] in predictions[policy]])
            print(f"{policy}: {len(predictions[policy])}/{len(samples)}", flush=True)

    summary = {"model": model_name, "prompt_version": router.PROMPT_VERSION, "samples": len(samples),
               "concurrency": concurrency, "seed": SEED, "blocks": blocks,
               "timing": "Router wall-clock after acquiring the client semaphore, including real API calls and correction retries",
               "warmup_model_calls_excluded": warmup["attempts"], "policies": {}}
    for policy, indexed in predictions.items():
        rows = [indexed[sample["id"]] for sample in samples]
        if policy == "llm_only" and any(row["source"] != "model" for row in rows):
            raise ValueError("The baseline did not send all requests to the model")
        score = score_run(samples, rows)
        score["all_labels_correct"] = len(samples) - len(score["failures"])
        summary["policies"][policy] = score
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    parser.add_argument("--concurrency", type=int, default=4, choices=range(1, 9))
    parser.add_argument("--live", action="store_true", help="Allow real calls to the configured provider")
    args = parser.parse_args()
    if not args.live:
        parser.error("The comparison calls a real provider and requires --live")
    baseline, added, samples = load_read_compare_data()
    if json.loads(json.dumps(samples)) != read_rows(HOLDOUT):
        raise ValueError("The generated requests differ from the frozen V7 holdout")
    args.output.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory(prefix="paper-intent-v7-live-") as directory:
        artifact = Path(directory) / "intent-cpu.json"
        training = [*baseline, *added]
        artifact.write_text(train(training, min_df=2).model_dump_json(), encoding="utf-8")
        summary = asyncio.run(compare(samples, artifact, args.output, args.concurrency))
    summary["training_count"] = len(training)
    summary["min_df"] = 2
    summary["thresholds"] = [cpu.DOMAIN_THRESHOLD, cpu.INTENT_THRESHOLD, cpu.MARGIN_THRESHOLD]
    (args.output / "report.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
