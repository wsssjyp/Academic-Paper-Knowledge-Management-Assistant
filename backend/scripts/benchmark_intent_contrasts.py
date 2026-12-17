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

    return validated_splits(baseline, augmentation, holdout, previous)


def validated_splits(baseline, augmentation, holdout, previous):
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


def load_read_compare_data() -> tuple[list[dict], list[dict], list[dict]]:
    original, paired, last_holdout = load_contrast_data()
    _, _, earlier_holdout = load_targeted_holdout()
    _, _, diagnostic_holdout = load_targeted_regression()
    _, v1_calibration, v1_holdout = load_dataset("v1")
    _, v3_calibration, v3_holdout = load_dataset("v3")
    baseline = [*original, *paired]
    fixture = runpy.run_path(str(FIXTURES / "cascade_read_compare_v7.py"))
    augmentation = []
    for group, intent, column in (("read", "read_sources", 0), ("compare", "analyze_sources", 1)):
        for index, pair in enumerate(fixture["TRAIN_PAIRS"], 1):
            family = f"train-readcmp7-{index:02}-{group}"
            for variant, (zh, en) in enumerate(fixture["TOPICS"], 1):
                augmentation.append({"id": f"{family}-{variant:02}", "split": "train", "batch_id": family,
                                     "focus_group": group, "text": pair[column].format(zh=zh, en=en),
                                     "expected": {"intents": [intent]}})
    holdout = expand_focus_holdout(fixture["HOLDOUT"])
    previous = [*baseline, *last_holdout, *earlier_holdout, *diagnostic_holdout,
                *v1_calibration, *v1_holdout, *v3_calibration, *v3_holdout]
    return validated_splits(baseline, augmentation, holdout, previous)


def audit_v6_read_confusions(baseline, artifact: Path) -> list[dict]:
    from app.agent.intent.cpu import load_cpu_model
    from audit_intent_focus import grams, inspect_case, rank
    from train_intent_cpu import read_rows

    source = Path(__file__).resolve().parents[2] / "docs/testing/intent-cascade-contrast-v6-2026-12-10"
    samples = read_rows(source / "holdout.jsonl")
    predictions = read_rows(source / "after-df2-predictions.jsonl")
    model = load_cpu_model(str(artifact))
    label_text = [(row.get("cpu_training_route") or row["expected"]["intents"][0], normalize_text(row["text"]))
                  for row in baseline]
    df = Counter(piece for _, text in label_text for piece in grams(text))
    evidence = []
    for sample, record in zip(samples, predictions, strict=True):
        if sample["id"] != record["id"]:
            raise ValueError("V6 predictions do not align with the recorded holdout")
        if record["expected_intent"] != "analyze_sources" or record["selected_intent"] != "read_sources":
            continue
        text = sample["text"]
        features = model._features(normalize_text(text))
        if not features or rank(model, features)[0][1] != "read_sources":
            raise ValueError(f"The V6 model no longer reproduces {sample['id']}")
        cues = [cue for cue in ("对比", "比较", "已选", "所选", "当前", "论文的", "方法", "研究设置", "实验设置",
                                "对比当前", "对比所选", "比较当前", "筛选准则", "不同") if cue in text]
        details = inspect_case(model, df, label_text, text, "analyze_sources", "read_sources", cues)
        evidence.append({"id": sample["id"], "text": text, "group": record["group"],
                         "actual_local_source": record["actual_local_source"], "joint": record["best_joint_score"],
                         "gold_joint": record["gold_joint_score"], "passed_thresholds": record["passed_thresholds"], **details})
    return evidence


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
        if not n:
            continue
        result[pair] = {"samples": n, "a_to_b": a_to_b, "b_to_a": b_to_a, "cross_confusions": a_to_b + b_to_a,
                        "cross_confusion_rate": (a_to_b + b_to_a) / n}
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New output directory")
    parser.add_argument("--suite", choices=("factorial", "read-compare-v7"), default="factorial")
    parser.add_argument("--export-cpu", action="store_true", help="Export the supplemented min_df=2 weights")
    args = parser.parse_args()
    read_compare = args.suite == "read-compare-v7"
    baseline, added, holdout = load_read_compare_data() if read_compare else load_contrast_data()
    args.output.mkdir(parents=True, exist_ok=False)
    write_jsonl(args.output / "holdout.jsonl", holdout)
    write_jsonl(args.output / "training-additions.jsonl", added)
    report = {"thresholds": DEFAULT_THRESHOLDS, "baseline_training_rows": len(baseline),
              "added_training_rows": len(added), "holdout_rows": len(holdout),
              "holdout_groups": dict(Counter(row["focus_group"] for row in holdout)), "variants": {}}
    report["suite"] = args.suite
    minimum_frequencies = (2,) if read_compare else (1, 2)
    with TemporaryDirectory(prefix="paper-intent-contrast-") as directory:
        for (phase, training), min_df in product((("before", baseline), ("after", [*baseline, *added])), minimum_frequencies):
            name = f"{phase}-df{min_df}"
            artifact = Path(directory) / f"{name}.json"
            summary, rows = evaluate_weights(training, holdout, artifact, min_df=min_df)
            summary.update(min_df=min_df, cross_confusions=confusions(rows))
            report["variants"][name] = summary
            write_jsonl(args.output / f"{name}-predictions.jsonl", rows)
            if read_compare and phase == "before":
                audit = audit_v6_read_confusions(baseline, artifact)
                write_jsonl(args.output / "v6-reviewed-cases.jsonl", audit)
                report["v6_reviewed_cases"] = dict(Counter(row["group"] for row in audit))
            if args.export_cpu and phase == "after" and min_df == 2:
                (args.output / "intent-cpu.json").write_bytes(artifact.read_bytes())
            print(json.dumps({"variant": name, "vocabulary": summary["vocabulary_size"],
                              "intent_correct": summary["classifier"]["intent_correct"], "audit": summary["confidence_audit"],
                              "routes": summary["all"]["counts"], "false_accepts": summary["all"]["accepted_mismatches"],
                              "cross_confusions": summary["cross_confusions"]}, ensure_ascii=False), flush=True)
    (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
