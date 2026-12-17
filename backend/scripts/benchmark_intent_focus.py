"""Compare V3 and V4 CPU weights on new experiment and fallback examples."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import runpy
from statistics import mean
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.intent import cpu
from benchmark_intent_cascade import DEFAULT_THRESHOLDS, FIXTURES, expand, load_dataset, local_metrics, probe_local, write_jsonl
from train_intent_cpu import train


def expand_focus_holdout(groups: list | tuple) -> list[dict]:
    rows = []
    for group in groups:
        for row in expand([group], "holdout"):
            expected_intent = "fallback" if group["focus_fallback"] else group["intents"][0]
            row.update(focus_group=group["topic"], expected_cpu_intent=expected_intent,
                       expected_domain=cpu.INTENT_DOMAINS[expected_intent])
            rows.append(row)
    return rows


def load_focus_dataset() -> tuple[list[dict], list[dict], list[dict]]:
    original, validation, regression = load_dataset("v3")
    _, old_validation, old_holdout = load_dataset("v1")
    data = runpy.run_path(str(FIXTURES / "cascade_focus_v4.py"))
    new_training = []
    for family, (intents, fallback, templates) in data["TRAINING"].items():
        for index, template in enumerate(templates, 1):
            batch = f"train-focus4-{family}-{index:02}"
            for variant, values in enumerate(data["TOPIC_PAIRS"], 1):
                row = {"id": f"{batch}-{variant:02}", "split": "train", "batch_id": batch,
                       "text": template.format(**values), "expected": {"intents": list(intents)}}
                if fallback:
                    row["cpu_training_route"] = "fallback"
                new_training.append(row)

    holdout = expand_focus_holdout(data["HOLDOUT"])

    def normalized(row):
        return cpu.normalize_text(row["text"]).rstrip(".!。?~").rstrip()

    seen_texts = {normalized(row) for row in [*original, *validation, *regression, *old_validation, *old_holdout]}
    seen_ids = {row["id"] for row in [*original, *validation, *regression, *old_validation, *old_holdout]}
    train_groups = {row["batch_id"] for row in [*original, *new_training]}
    if train_groups & {row["batch_id"] for row in holdout}:
        raise ValueError("A template group crosses the training and new holdout splits")
    for row in [*new_training, *holdout]:
        text = normalized(row)
        if text in seen_texts or row["id"] in seen_ids:
            raise ValueError(f"A focus sample duplicates a recorded ID or normalized request: {row['id']}")
        seen_texts.add(text)
        seen_ids.add(row["id"])
    return original, new_training, holdout


def load_targeted_regression() -> tuple[list[dict], list[dict], list[dict]]:
    original, focus_training, regression = load_focus_dataset()
    _, previous_validation, previous_holdout = load_dataset("v3")
    _, first_validation, first_holdout = load_dataset("v1")
    baseline = [*original, *focus_training]
    data = runpy.run_path(str(FIXTURES / "cascade_focus_v5.py"))
    history = [*baseline, *regression, *previous_validation, *previous_holdout, *first_validation, *first_holdout]
    seen = {cpu.normalize_text(row["text"]).rstrip(".!。?~").rstrip() for row in history}
    additions = []
    for family, focus_group, intents, fallback, texts in data["TRAINING"]:
        batch = f"train-focus5-{family}"
        for index, text in enumerate(texts, 1):
            normalized = cpu.normalize_text(text).rstrip(".!。?~").rstrip()
            if normalized in seen:
                raise ValueError(f"Targeted training repeats a recorded request: {batch}-{index:02}")
            seen.add(normalized)
            row = {"id": f"{batch}-{index:02}", "split": "train", "batch_id": batch, "text": text,
                   "focus_group": focus_group, "expected": {"intents": list(intents)}}
            if fallback:
                row["cpu_training_route"] = "fallback"
            additions.append(row)
    return baseline, additions, regression


def load_targeted_holdout() -> tuple[list[dict], list[dict], list[dict]]:
    baseline, additions, regression = load_targeted_regression()
    _, prior_validation, prior_holdout = load_dataset("v3")
    _, first_validation, first_holdout = load_dataset("v1")
    groups = runpy.run_path(str(FIXTURES / "cascade_focus_v5_holdout.py"))["HOLDOUT"]
    holdout = expand_focus_holdout(groups)
    history = [*baseline, *additions, *regression, *prior_validation, *prior_holdout, *first_validation, *first_holdout]

    def normalize(row):
        return cpu.normalize_text(row["text"]).rstrip(".!。?~").rstrip()

    seen_ids = {row["id"] for row in history}
    seen_text = {normalize(row) for row in history}
    seen_groups = {row["batch_id"] for row in history}
    if seen_groups & {row["batch_id"] for row in holdout}:
        raise ValueError("The new holdout reuses a previous template group")
    for row in holdout:
        text = normalize(row)
        if text in seen_text or row["id"] in seen_ids:
            raise ValueError(f"The new holdout reuses a recorded ID or normalized request: {row['id']}")
        seen_text.add(text)
        seen_ids.add(row["id"])
    return baseline, additions, holdout


def confidence_row(model: cpu.CpuIntentModel, sample: dict, local: dict) -> dict:
    text = sample["text"]
    gold_domain = sample["expected_domain"]
    gold_intent = sample["expected_cpu_intent"]
    result = {"id": sample["id"], "group": sample["focus_group"], "expected_domain": gold_domain,
              "expected_intent": gold_intent, "selected_domain": None, "selected_intent": None,
              "gold_domain_score": None, "gold_joint_score": None, "best_domain_score": None,
              "best_joint_score": None, "margin": None, "passed_thresholds": False,
              "actual_local_source": local["source"], "local_eligible": sample["local_eligible"],
              "local_decision": local["decision"]}
    features = model._features(cpu.normalize_text(text))
    if not features:
        return result

    domains = model.domains.predict(features)
    domain, domain_score = domains[0]
    candidates = sorted(((dp * ip, intent) for label, dp in domains[:2]
                         for intent, ip in model.intents[label].predict(features)[:2]), reverse=True)
    (joint, intent), (second, _) = candidates[:2]
    gold_probability = dict(domains).get(gold_domain, 0.0)
    gold_classifier = model.intents.get(gold_domain)
    gold_joint = gold_probability * (
        dict(gold_classifier.predict(features)).get(gold_intent, 0.0) if gold_classifier else 0.0
    )
    return {**result, "selected_domain": domain, "selected_intent": intent, "gold_domain_score": gold_probability,
            "gold_joint_score": gold_joint, "best_domain_score": domain_score, "best_joint_score": joint,
            "margin": joint - second, "passed_thresholds": model.classify(text) is not None}


def subgroup_metrics(rows: list[dict]) -> dict:
    count = len(rows)
    scored = [row for row in rows if row["selected_domain"] is not None]
    correct_domain = sum(row["selected_domain"] == row["expected_domain"] for row in rows)
    correct_intent = sum(row["selected_intent"] == row["expected_intent"] for row in rows)
    eligible = [row for row in rows if row["local_eligible"]]
    ineligible = [row for row in rows if not row["local_eligible"]]
    false_accepted = [row["id"] for row in ineligible if row["actual_local_source"] != "fallback"]
    false_accepted.extend(row["id"] for row in eligible if row["actual_local_source"] != "fallback"
                          and row["local_decision"]["primary_intent"] != row["expected_intent"])
    confusions = Counter(row["selected_intent"] or "<no_features>" for row in rows
                         if row["selected_intent"] != row["expected_intent"])
    return {"samples": count, "scored": len(scored), "domain_correct": correct_domain, "domain_accuracy": correct_domain / count,
            "intent_correct": correct_intent, "intent_accuracy": correct_intent / count,
            "mean_gold_domain_score": mean(row["gold_domain_score"] for row in scored) if scored else None,
            "mean_gold_joint_score": mean(row["gold_joint_score"] for row in scored) if scored else None,
            "low_or_unscored": sum(not row["passed_thresholds"] for row in rows),
            "correct_and_passed": sum(row["passed_thresholds"] and row["selected_intent"] == row["expected_intent"] for row in rows),
            "local_accepted": sum(row["actual_local_source"] != "fallback" for row in rows),
            "local_eligible": len(eligible), "local_ineligible": len(ineligible),
            "false_acceptance_count": len(false_accepted), "false_acceptance_ids": sorted(false_accepted),
            "ineligible_false_acceptance_rate": sum(row["actual_local_source"] != "fallback" for row in ineligible) / len(ineligible)
            if ineligible else None, "intent_confusions": dict(confusions)}


def evaluate_weights(training: list[dict], samples: list[dict], artifact: Path,
                     *, min_df: int = 2) -> tuple[dict, list[dict]]:
    model = train(training, min_df=min_df)
    artifact.write_text(model.model_dump_json(), encoding="utf-8")
    local = probe_local(samples, artifact, DEFAULT_THRESHOLDS)
    rows = [confidence_row(model, sample, prediction) for sample, prediction in zip(samples, local, strict=True)]
    groups = {group: subgroup_metrics([row for row in rows if row["group"] == group])
              for group in dict.fromkeys(row["group"] for row in rows)}
    summary = {"training_count": len(training), "vocabulary_size": len(model.vocabulary), "groups": groups,
               "experiment": subgroup_metrics([row for row in rows if row["expected_domain"] == "experiment"]),
               "fallback": subgroup_metrics([row for row in rows if row["expected_domain"] == "fallback"]),
               "classifier": subgroup_metrics(rows),
               "confidence_audit": dict(Counter(reason for row in rows if (reason := audit_reason(row)))),
               "all": local_metrics(samples, local)}
    return summary, rows


def audit_reason(row: dict) -> str | None:
    domain_threshold, joint_threshold, margin_threshold = DEFAULT_THRESHOLDS
    if row["selected_domain"] is None:
        return "no_features"
    if row["best_domain_score"] < domain_threshold:
        return "domain_score"
    if row["best_joint_score"] < joint_threshold:
        return "joint_score"
    if row["margin"] < margin_threshold:
        return "margin"
    if row["expected_intent"] != row["selected_intent"]:
        return "passed_but_wrong"
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New output directory")
    parser.add_argument("--export-cpu", action="store_true", help="Save the newer model in the output directory")
    parser.add_argument("--suite", choices=("v4", "v5-regression", "v5-holdout"), default="v4")
    args = parser.parse_args()
    if args.suite == "v4":
        versions = ("v3", "v4")
        original, additions, samples = load_focus_dataset()
    elif args.suite == "v5-regression":
        versions = ("v4", "v5")
        original, additions, samples = load_targeted_regression()
    else:
        versions = ("v4", "v5")
        original, additions, samples = load_targeted_holdout()
    args.output.mkdir(parents=True, exist_ok=False)
    write_jsonl(args.output / "holdout.jsonl", samples)
    report = {"new_training_rows": len(additions), "holdout_rows": len(samples), "thresholds": DEFAULT_THRESHOLDS}
    if args.suite == "v5-regression":
        report["sample_scope"] = "V4 diagnostic holdout reused as a regression suite after targeted augmentation"
        write_jsonl(args.output / "training-additions.jsonl", additions)
    elif args.suite == "v5-holdout":
        report["sample_scope"] = "New holdout for unchanged V4 and V5 datasets and default thresholds"
    with TemporaryDirectory(prefix="paper-intent-focus-") as directory:
        for name, training in zip(versions, (original, [*original, *additions]), strict=True):
            artifact = Path(directory) / f"{name}.json"
            report[name], predictions = evaluate_weights(training, samples, artifact)
            write_jsonl(args.output / f"{name}-predictions.jsonl", predictions)
            if args.suite == "v5-regression" and name == versions[0]:
                audit = [{**row, "text": sample["text"], "reason": reason}
                         for row, sample in zip(predictions, samples, strict=True) if (reason := audit_reason(row))]
                report["baseline_audit"] = {"by_reason": dict(Counter(row["reason"] for row in audit)),
                                            "by_group": dict(Counter(row["group"] for row in audit))}
                write_jsonl(args.output / "review-cases.jsonl", audit)
            if name == versions[1] and args.export_cpu:
                (args.output / "intent-cpu.json").write_bytes(artifact.read_bytes())
    (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({name: {group: report[name][group] for group in ("experiment", "fallback")} for name in versions}, ensure_ascii=False))


if __name__ == "__main__":
    main()
