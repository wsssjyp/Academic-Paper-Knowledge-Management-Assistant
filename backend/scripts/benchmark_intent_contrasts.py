"""Hold out fresh matched requests and compare training augmentation × minimum document frequency."""
from __future__ import annotations

import argparse
from collections import Counter
from itertools import product
import json
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.intent.cpu import normalize_text
from benchmark_intent_cascade import FIXTURES, load_dataset, write_jsonl
from benchmark_intent_focus import DEFAULT_THRESHOLDS, evaluate_weights, expand_focus_holdout, load_targeted_holdout, load_targeted_regression


def load_contrast_data() -> tuple[list[dict], list[dict], list[dict]]:
    original, targeted, recent_holdout = load_targeted_holdout()
    _, _, earlier_regression = load_targeted_regression()
    _, original_validation, original_holdout = load_dataset("v1")
    _, revised_validation, reviewed_holdout = load_dataset("v3")
    baseline = [*original, *targeted]
    fixture = runpy.run_path(str(FIXTURES / "cascade_contrast_v6.py"))
    augmentation = []
    for group, intents, defer, topics, templates in fixture["TRAINING"]:
        for index, template in enumerate(templates, 1):
            family = f"train-contrast6-{group}-{index:02}"
            for variant, (zh, en) in enumerate(topics, 1):
                row = {"id": f"{family}-{variant:02}", "split": "train", "batch_id": family,
                       "focus_group": group, "text": template.format(zh=zh, en=en), "expected": {"intents": list(intents)}}
                if defer:
                    row["cpu_training_route"] = "fallback"
                augmentation.append(row)
    holdout = expand_focus_holdout(fixture["HOLDOUT"])
    previous = [*baseline, *recent_holdout, *earlier_regression, *original_validation, *original_holdout,
                *revised_validation, *reviewed_holdout]

    def normalize(row):
        return normalize_text(row["text"]).rstrip(".!。?~").rstrip()

    known_ids = {row["id"] for row in previous}
    known_texts = {normalize(row) for row in previous}
    train_and_earlier_groups = {row["batch_id"] for row in [*previous, *augmentation]}
    if train_and_earlier_groups & {row["batch_id"] for row in holdout}:
        raise ValueError("A contrast holdout group was already used")
    for row in [*augmentation, *holdout]:
        text = normalize(row)
        if row["id"] in known_ids or text in known_texts:
            raise ValueError(f"Repeated contrast example: {row['id']}")
        known_ids.add(row["id"])
        known_texts.add(text)
    return baseline, augmentation, holdout


def confusions(rows: list[dict]) -> dict:
    pairs = {
        "read_vs_compare": ("read", "compare", "read_sources", "analyze_sources"),
        "design_vs_design_write": ("design", "design_write", "design_experiment", "fallback"),
    }
    result = {}
    for pair, (group_a, group_b, intent_a, intent_b) in pairs.items():
        a_rows = [row for row in rows if row["group"] == group_a]
        b_rows = [row for row in rows if row["group"] == group_b]
        a_to_b = sum(row["selected_intent"] == intent_b for row in a_rows)
        b_to_a = sum(row["selected_intent"] == intent_a for row in b_rows)
        n = len(a_rows) + len(b_rows)
        result[pair] = {"samples": n, "a_to_b": a_to_b, "b_to_a": b_to_a, "cross_confusions": a_to_b + b_to_a,
                        "cross_confusion_rate": (a_to_b + b_to_a) / n}
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New output directory")
    args = parser.parse_args()
    baseline, added, holdout = load_contrast_data()
    args.output.mkdir(parents=True, exist_ok=False)
    write_jsonl(args.output / "holdout.jsonl", holdout)
    write_jsonl(args.output / "training-additions.jsonl", added)
    report = {"thresholds": DEFAULT_THRESHOLDS, "baseline_training_rows": len(baseline),
              "added_training_rows": len(added), "holdout_rows": len(holdout),
              "holdout_groups": dict(Counter(row["focus_group"] for row in holdout)), "variants": {}}
    with TemporaryDirectory(prefix="paper-intent-contrast-") as directory:
        for (phase, training), min_df in product((("before", baseline), ("after", [*baseline, *added])), (1, 2)):
            name = f"{phase}-df{min_df}"
            artifact = Path(directory) / f"{name}.json"
            summary, rows = evaluate_weights(training, holdout, artifact, min_df=min_df)
            summary.update(min_df=min_df, cross_confusions=confusions(rows))
            report["variants"][name] = summary
            write_jsonl(args.output / f"{name}-predictions.jsonl", rows)
            print(json.dumps({"variant": name, "vocabulary": summary["vocabulary_size"],
                              "intent_correct": summary["classifier"]["intent_correct"], "audit": summary["confidence_audit"],
                              "routes": summary["all"]["counts"], "false_accepts": summary["all"]["accepted_mismatches"],
                              "cross_confusions": summary["cross_confusions"]}, ensure_ascii=False), flush=True)
    (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
