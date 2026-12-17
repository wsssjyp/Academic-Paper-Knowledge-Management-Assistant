"""Capture new40 only after an explicit, hash-bound human annotation review."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/testing/unified-repair-2026-11-02"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--human-review", type=Path, required=True)
    args = parser.parse_args()
    if not args.live:
        parser.error("Paid provider capture requires --live")
    samples_path = OUT / "intent-candidates40.jsonl"
    samples = [json.loads(line) for line in samples_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    reviewed = json.loads(args.human_review.read_text(encoding="utf-8"))
    expected_ids = {sample["id"] for sample in samples}
    digest = hashlib.sha256(samples_path.read_bytes()).hexdigest()
    if (reviewed.get("candidate_sha256") != digest or not reviewed.get("reviewer") or not reviewed.get("reviewed_at")
            or reviewed.get("status") != "approved" or set(reviewed.get("approved_case_ids", [])) != expected_ids):
        parser.error("Human review must approve the exact frozen candidate hash and all 40 case IDs")
    os.environ.update(CONTEXT_MANAGEMENT_ENABLED="false", INTENT_ROUTER_MODE="off", SANDBOX_ENABLED="false",
                      SANDBOX_USER_ENABLED="false", ENABLE_WORKERS="false")
    sys.path.insert(0, str(ROOT / "backend"))
    sys.path.insert(0, str(ROOT / "backend/scripts"))
    from predict_intent_router import capture
    from evaluate_intent_router import evaluate, read_jsonl
    from app.config import settings
    prediction_path = OUT / "intent-approved40-predictions.jsonl"
    asyncio.run(capture(samples, prediction_path, model_name=settings.chat_model))
    result = evaluate(samples, read_jsonl(prediction_path))
    result.update(candidate_sha256=digest, human_review=reviewed,
                  observed_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                  gold_scope="Human-reviewed synthetic labels, not representative production traffic")
    (OUT / "intent-approved40-report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
