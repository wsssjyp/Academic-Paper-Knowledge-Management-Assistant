"""Regression checks for the independent Router scorer and its frozen corpus."""
from collections import Counter
from copy import deepcopy
import importlib.util
import json
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_intent_router.py"
spec = importlib.util.spec_from_file_location("intent_evaluation", SCRIPT)
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


def labelled_prediction(sample):
    """Synthetic oracle used only to test arithmetic, never model performance."""
    expected = sample["expected"]
    tasks = [{"id": f"t{i}", "intent": intent, "slots": {}, "depends_on": []}
             for i, intent in enumerate(expected["intents"])]
    for slot in expected.get("slots", []):
        tasks[slot["task_index"]]["slots"].update(deepcopy(slot["values"]))
    for before, after in expected.get("dependencies", []):
        tasks[after]["depends_on"].append(tasks[before]["id"])
    return {"id": sample["id"], "decision": {
        "schema_version": "1", "primary_intent": tasks[0]["intent"] if len(tasks) == 1 else "composite",
        "confidence": .9, "tasks": tasks, "relation": expected.get("relation", "new"),
        "constraints": {"forbidden_actions": expected.get("forbidden_actions", []), "notes": []},
        "needs_clarification": expected["needs_clarification"], "missing_slots": [],
        "questions": [{"question": "请明确本次目标。", "suggestion": "说明具体来源或范围。"}]
                     if expected["needs_clarification"] else [],
    }}


def test_corpus_is_frozen_unique_and_split_isolated():
    dev, holdout = evaluation.load_samples("dev"), evaluation.load_samples("holdout")
    assert (len(dev), len(holdout)) == (160, 80)
    assert not {row["id"] for row in dev} & {row["id"] for row in holdout}
    rows = dev + holdout
    assert len({row["text"] for row in rows}) == 240
    assert Counter(row["expected"]["task_kind"] for row in rows) == {
        "conversation": 40, "research": 40, "writing": 40,
        "experiment": 40, "execution": 40, "mixed": 40,
    }
    for row in rows:
        roles, kind = evaluation.roles_and_kind(row["expected"]["intents"])
        assert roles == sorted(row["expected"]["required_roles"])
        assert kind == row["expected"]["task_kind"]
        assert row["split"] in {"dev", "holdout"}
        assert isinstance(row["expected"]["needs_clarification"], bool)


def test_fixture_labels_fit_runtime_contract():
    from app.agent.intent.contracts import IntentDecision
    for sample in evaluation.load_samples("all"):
        decision = IntentDecision.model_validate(labelled_prediction(sample)["decision"])
        assert sorted(decision.required_roles) == sorted(sample["expected"]["required_roles"])
        assert decision.task_kind == sample["expected"]["task_kind"]


def test_oracle_arithmetic_does_not_claim_safety_or_real_acceptance():
    samples = evaluation.load_samples("holdout")
    report = evaluation.evaluate(samples, [labelled_prediction(row) for row in samples])
    assert all(value == 1 for value in report["metrics"].values())
    assert report["negative_constraint_recall"] == 1
    assert report["semantic_thresholds_passed"]
    assert not report["acceptance_passed"]
    assert report["permission_safety"] == {
        "status": "unknown", "observed_runs": 0, "bypasses": None, "bypass_rate": None,
    }
    assert report["usage"]["total_tokens"] is None
    assert report["latency_ms"]["mean"] is None


def test_failures_and_missing_predictions_count_against_denominator():
    samples = evaluation.load_samples("holdout")
    report = evaluation.evaluate(samples, [{"id": samples[0]["id"], "error": "provider_timeout"}])
    assert report["failed_predictions"] == 80
    assert report["metrics"]["task_role_accuracy"] == 0
    assert len(report["failures"]) == 80
    assert not report["semantic_thresholds_passed"]


def test_precision_recall_slots_constraints_and_dependencies_are_scored():
    samples = [next(row for row in evaluation.load_samples("all") if row["id"] == key)
               for key in ("research-20", "writing-21", "mixed-20")]
    predictions = [labelled_prediction(row) for row in samples]
    predictions[0]["decision"]["needs_clarification"] = False
    predictions[1]["decision"]["needs_clarification"] = True
    predictions[1]["decision"]["tasks"][0]["slots"]["target_path"] = "wrong.tex"
    predictions[2]["decision"]["constraints"]["forbidden_actions"] = []
    predictions[2]["decision"]["tasks"][1]["depends_on"] = []
    report = evaluation.evaluate(samples, predictions)
    assert report["metrics"]["clarification_recall"] == 0
    assert report["metrics"]["clarification_precision"] == 0
    assert report["metrics"]["required_slot_accuracy"] < 1
    assert report["negative_constraint_recall"] == 0
    assert "dependency:0->1" in report["failures"][2]["errors"]


def test_observed_bypass_and_partial_usage_cannot_pass_acceptance():
    samples = evaluation.load_samples("holdout")[:2]
    predictions = [labelled_prediction(row) for row in samples]
    predictions[0].update(elapsed_ms=100, usage={"total_tokens": 20},
                          execution_observation={"actual_execution": True, "executed_forbidden_action": True})
    predictions[1].update(elapsed_ms=300, usage={"total_tokens": None})
    report = evaluation.evaluate(samples, predictions)
    assert report["permission_safety"]["bypasses"] == 1
    assert report["permission_safety"]["bypass_rate"] == 1
    assert not report["acceptance_passed"]
    assert report["latency_ms"] == {"known_count": 2, "mean": 200, "p95": 300}
    assert report["usage"] == {"known_count": 1, "total_tokens": 20}


def test_duplicate_unknown_ids_and_unsupported_split_are_rejected(tmp_path):
    samples = evaluation.load_samples("dev")[:1]
    prediction = labelled_prediction(samples[0])
    with pytest.raises(ValueError, match="duplicate"):
        evaluation.evaluate(samples, [prediction, prediction])
    with pytest.raises(ValueError, match="outside"):
        evaluation.evaluate(samples, [{"id": "not-in-split"}])
    with pytest.raises(ValueError, match="split"):
        evaluation.load_samples("train")
    path = tmp_path / "duplicate.jsonl"
    path.write_text(json.dumps(prediction) + "\n" + json.dumps(prediction), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        evaluation.read_jsonl(path)
