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

    holdout = []
    for group in data["HOLDOUT"]:
        for row in expand([group], "holdout"):
            expected_intent = "fallback" if group["focus_fallback"] else group["intents"][0]
            row.update(focus_group=group["topic"], expected_cpu_intent=expected_intent,
                       expected_domain=cpu.INTENT_DOMAINS[expected_intent])
            holdout.append(row)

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


def evaluate_weights(training: list[dict], samples: list[dict], artifact: Path) -> tuple[dict, list[dict]]:
    model = train(training)
    artifact.write_text(model.model_dump_json(), encoding="utf-8")
    local = probe_local(samples, artifact, DEFAULT_THRESHOLDS)
    rows = [confidence_row(model, sample, prediction) for sample, prediction in zip(samples, local, strict=True)]
    groups = {group: subgroup_metrics([row for row in rows if row["group"] == group])
              for group in ("design", "interpret", "compound", "context", "control")}
    summary = {"training_count": len(training), "groups": groups,
               "experiment": subgroup_metrics([row for row in rows if row["expected_domain"] == "experiment"]),
               "fallback": subgroup_metrics([row for row in rows if row["expected_domain"] == "fallback"]),
               "all": local_metrics(samples, local)}
    return summary, rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New output directory")
    parser.add_argument("--export-cpu", action="store_true", help="Save V4 weights in the output directory")
    args = parser.parse_args()
    original, additions, samples = load_focus_dataset()
    args.output.mkdir(parents=True, exist_ok=False)
    write_jsonl(args.output / "holdout.jsonl", samples)
    report = {"new_training_rows": len(additions), "holdout_rows": len(samples), "thresholds": DEFAULT_THRESHOLDS}
    with TemporaryDirectory(prefix="paper-intent-focus-") as directory:
        for name, training in (("v3", original), ("v4", [*original, *additions])):
            artifact = Path(directory) / f"{name}.json"
            report[name], predictions = evaluate_weights(training, samples, artifact)
            write_jsonl(args.output / f"{name}-predictions.jsonl", predictions)
            if name == "v4" and args.export_cpu:
                (args.output / "intent-cpu.json").write_bytes(artifact.read_bytes())
    (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({name: {group: report[name][group] for group in ("experiment", "fallback")} for name in ("v3", "v4")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
