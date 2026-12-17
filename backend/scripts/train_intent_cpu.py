"""Train and optionally evaluate the CPU intent cascade without a provider."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.intent.cpu import (
    CONTEXT_FEATURE_VALUE, INTENT_DOMAINS, CpuIntentModel, context_features, normalize_text, recognize_by_cpu,
)
from evaluate_intent_router import _matches


def train(rows: list[dict], *, min_df: int = 2, include_context: bool = False) -> CpuIntentModel:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression

    if any(row.get("split") == "holdout" for row in rows):
        raise ValueError("Holdout rows cannot be used for training")
    examples = []
    for row in rows:
        intents = row["expected"]["intents"]
        text = normalize_text(row["text"])
        if row.get("cpu_training_route") == "fallback":
            examples.append((text, "fallback", row.get("context", {})))
        elif len(intents) == 1:
            examples.append((text, intents[0], row.get("context", {})))
    texts, intents, contexts = zip(*examples, strict=True)
    domains = [INTENT_DOMAINS[intent] for intent in intents]
    vectorizer = TfidfVectorizer(analyzer="char", ngram_range=(2, 3), min_df=min_df,
                                sublinear_tf=True, lowercase=False)
    features = vectorizer.fit_transform(texts)
    columns = []
    if include_context:
        from scipy.sparse import hstack
        from sklearn.feature_extraction import DictVectorizer

        signals = [{signal: CONTEXT_FEATURE_VALUE for signal in context_features(text, context)}
                   for text, context in zip(texts, contexts, strict=True)]
        if any(signals):
            vectorize_signals = DictVectorizer()
            indicators = vectorize_signals.fit_transform(signals)
            columns = vectorize_signals.get_feature_names_out().tolist()
            features = hstack((features, indicators), format="csr")

    def fit(matrix, labels):
        if len(set(labels)) == 1:
            return {"labels": [labels[0]], "weights": [], "bias": []}
        model = LogisticRegression(C=16, class_weight="balanced", max_iter=500)
        model.fit(matrix, labels)
        return {"labels": model.classes_.tolist(), "weights": model.coef_.tolist(), "bias": model.intercept_.tolist()}

    intent_classifiers = {}
    for domain in sorted(set(domains)):
        indices = [i for i, label in enumerate(domains) if label == domain]
        intent_classifiers[domain] = fit(features[indices], [intents[i] for i in indices])
    return CpuIntentModel.model_validate({"version": 2 if columns else 1, "vocabulary": vectorizer.vocabulary_,
        "idf": vectorizer.idf_.tolist(), "context_columns": columns,
        "domains": fit(features, domains), "intents": intent_classifiers})


def read_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def evaluate(rows: list[dict], *, artifact: Path) -> dict:
    """Score accepted CPU decisions and count requests left for the existing Router."""
    accepted = 0
    mismatches = []
    for row in rows:
        context = row.get("context", {})
        decision = recognize_by_cpu(row["text"], context, str(artifact))
        if decision is None:
            continue
        accepted += 1
        expected = row["expected"]
        task = decision.tasks[0]
        if (expected["intents"] != [task.intent] or expected.get("needs_clarification")
                or expected.get("forbidden_actions") or expected.get("relation", "new") != "new"
                or any(slot["task_index"] != 0 or not _matches(task.slots, slot["values"])
                       for slot in expected.get("slots", []))):
            mismatches.append(row["id"])
    return {"samples": len(rows), "cpu_accepted": accepted,
            "cpu_abstained": len(rows) - accepted, "mismatches": mismatches}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", type=Path,
                        default=Path(__file__).resolve().parents[1] / "tests/fixtures/intent_router/dev.jsonl")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--context-features", action="store_true", help="Learn UI and L0 signals from fixture context")
    parser.add_argument("--holdout", type=Path, help="Score the exported model on a separate file")
    args = parser.parse_args()
    if args.holdout and args.train.resolve() == args.holdout.resolve():
        parser.error("Training and holdout must use different files")
    model = train(read_rows(args.train), include_context=args.context_features)
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(model.model_dump_json())
    if args.holdout:
        print(json.dumps(evaluate(read_rows(args.holdout), artifact=args.output)))


if __name__ == "__main__":
    main()
