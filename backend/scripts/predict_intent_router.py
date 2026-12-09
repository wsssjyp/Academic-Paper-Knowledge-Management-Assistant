"""Explicit opt-in Router-only provider evaluation; never executes business tools.

Run from backend: python scripts/predict_intent_router.py --live --split dev --output predictions.jsonl
The output is sensitive evaluation data. Use fictional fixtures and an isolated output file.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import AIMessage, HumanMessage


def sample_state(sample: dict, *, model: str | None = None) -> dict:
    """Project inputs only: expected labels and tags cannot reach the Router."""
    context = sample.get("context", {})
    run_id = f"eval:{sample['id']}"
    messages = []
    for index, message in enumerate(context.get("recent_messages", [])):
        cls = AIMessage if message.get("role") == "assistant" else HumanMessage
        messages.append(cls(content=message.get("content", message.get("text", "")),
            id=message.get("id", f"history-{index}")))
    previous = context.get("previous_decision")
    if previous:
        # Fictional context supplied by the fixture, never the expected label.
        messages.append(HumanMessage(content=json.dumps(previous, ensure_ascii=False), id="previous-input"))
    prior_ids = [m.id for m in messages if m.id]
    messages.append(HumanMessage(content=sample["text"], id=context.get("current_message_id", "user-current"),
        additional_kwargs={"run_id": run_id}))
    return {"context_input": messages, "control": {"run_id": run_id,
        "project_id": context.get("project_id"),
        "research_options": {key: context.get(key, []) for key in ("selected_paper_ids", "selected_material_ids")}},
        "intent_state": {"revision": 1, "model": model, "timeout_seconds": 20,
            "input_char_budget": 16000, "previous_decision": previous,
            "previous_source_message_ids": prior_ids},
        "evidence": [{"paper_id": ref.removeprefix("paper:")}
            for ref in context.get("available_source_refs", []) if ref.startswith("paper:")]}


class CaptureRuntime:
    """A single bounded provider request context, without graph or persistence."""
    def __init__(self, model):
        from app.agent.governance import Governance
        self.intent_model = model
        self.governance = Governance()

    def _governance(self, state):
        return self.governance

    @staticmethod
    def _budget_snapshot(governance):
        return {key: getattr(governance.budget, key) for key in ("iterations", "tokens", "cost")}


async def capture(samples: list[dict], output: Path, *, model_name: str | None = None) -> None:
    from app.agent.intent.router import recognize
    from app.agent.llm import build_router_model
    from app.config import settings
    model = build_router_model(model_name)
    # Exclusive creation prevents mixing runs or replacing previous evidence.
    with output.open("x", encoding="utf-8") as stream:
        for sample in samples:
            state = sample_state(sample, model=model_name or settings.chat_model)
            result = (await recognize(CaptureRuntime(model), state))["intent_state"]
            records = result["usage"]
            totals = [item.get("total_tokens") for item in records]
            source = result["recognition_source"]
            row = {"id": sample["id"], "decision": result.get("decision"), "error": result.get("error"),
                "recognition_source": source, "model": result["model"] if source == "model" else None,
                "prompt_version": result["prompt_version"],
                "elapsed_ms": result["elapsed_ms"], "attempts": result["attempts"],
                "usage": {"total_tokens": sum(totals) if source in {"rule", "cpu"} or
                    (totals and all(isinstance(t, int) for t in totals)) else None},
                "usage_records": records}
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            stream.flush()
            print(f"{sample['id']}: {result['status']}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Explicitly permit paid provider calls")
    parser.add_argument("--split", choices=("dev", "holdout"), default="dev")
    parser.add_argument("--model")
    parser.add_argument("--limit", type=int, help="Optional positive smoke-test sample count")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not args.live:
        parser.error("Provider calls require --live; use evaluate_intent_router.py for offline scoring")
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit must be positive")
    from evaluate_intent_router import load_samples
    samples = load_samples(args.split)
    asyncio.run(capture(samples[:args.limit] if args.limit else samples, args.output, model_name=args.model))


if __name__ == "__main__":
    main()
