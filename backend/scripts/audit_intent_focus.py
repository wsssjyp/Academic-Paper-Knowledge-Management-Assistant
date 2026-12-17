"""Inspect label confusions and n-gram evidence for the frozen V5 holdout."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from itertools import combinations
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.intent import cpu
from benchmark_intent_focus import load_targeted_holdout
from train_intent_cpu import read_rows, train


CUES = {
    "design-cache-placement-02": ("Set up", "study", "compared fairly", "peak memory"),
    "design-perturbation-order-02": ("Devise", "by varying", "augmentation order", "identical groups"),
    "design-index-recall-02": ("structure", "benchmark", "same queries", "configurations"),
    "interpret-label-agreement-02": ("rater agreement", "rose from", "stayed", "Explain"),
    "compound-find-justify-01": ("先找到", "可引用", "再落笔", "写一段"),
    "compound-find-justify-02": ("find", "so the", "related-work", "draft", "cite"),
    "compound-interpret-edit-01": ("分层指标", "差值", "并把", "改成"),
    "compound-read-draft-01": ("所选", "提炼", "再把", "写进", "论文摘要"),
    "compound-design-write-01": ("拟定", "对照实验", "并整理", "论文附录"),
    "compound-design-write-02": ("Devise", "study", "and produce", "methods paragraph"),
    "context-style-reference-01": ("后一个", "刚刚", "解释方式"),
    "control-greeting-01": ("下午好",),
    "control-greeting-02": ("Good", "evening"),
    "control-compare-methods-01": ("比较", "已选", "文献", "方法"),
    "control-compare-two-01": ("对比", "两篇", "论文", "方法"),
    "control-single-for-compare-01": ("对比", "所选", "两篇", "论文方法"),
}

LABELS = {"answer_question": "问答", "retrieve_sources": "检索", "read_sources": "阅读",
          "analyze_sources": "文献对比", "draft_text": "写作", "design_experiment": "实验设计",
          "interpret_results": "结果解读", "compile_document": "编译", "fallback": "上下文兜底", None: "无特征"}


def grams(text: str) -> set[str]:
    return {text[i:i+n] for n in (2, 3) for i in range(len(text) - n + 1)}


def rank(model, features):
    domains = model.domains.predict(features)
    return sorted(((p * q, intent) for domain, p in domains[:2]
                   for intent, q in model.intents[domain].predict(features)[:2]), reverse=True)


def score(model, features, intent):
    domain = cpu.INTENT_DOMAINS[intent]
    return dict(model.domains.predict(features))[domain] * dict(model.intents[domain].predict(features))[intent]


def probes(model, text):
    normalized = cpu.normalize_text(text)
    variants = {
        "trim_sentence_punctuation": normalized.strip(" .!?。！？；;…～"),
        "space_punctuation": " ".join(re.sub(r"[,，。!?！？;；‘’“”]|\.(?!\d)", " ", normalized).split()),
        "canonical_leading_decimals": re.sub(r"(?<![\w.])\.(?=\d)", "0.", normalized),
    }
    result = {}
    for name, value in variants.items():
        features = model._features(value)
        result[name] = rank(model, features)[0][1] if features else None
    return result


def inspect_case(model, df, corpus_by_label, text, gold, predicted, cues):
    normalized = cpu.normalize_text(text)
    features = model._features(normalized)
    cue_rows = []
    for cue in cues:
        term = cpu.normalize_text(cue)
        relevant = sorted(grams(term))
        evidence = [{"gram": piece, "df": df[piece], "model_feature": piece in model.vocabulary}
                    for piece in relevant]
        cue_rows.append({"cue": cue, "in_request": term in normalized,
                         "training_examples_by_label": dict(Counter(label for label, text in corpus_by_label if term in text)),
                         "ngrams": evidence})
    impacts = []
    if predicted:
        vocabulary = {index: piece for piece, index in model.vocabulary.items()}
        baseline = score(model, features, predicted) - score(model, features, gold)
        for index in features:
            omitted = {key: value for key, value in features.items() if key != index}
            gap = score(model, omitted, predicted) - score(model, omitted, gold)
            impacts.append({"gram": vocabulary[index], "tfidf": features[index], "df": df[vocabulary[index]],
                            "wrong_minus_gold_gap_change": baseline - gap})
        impacts.sort(key=lambda item: item["wrong_minus_gold_gap_change"], reverse=True)
    return {"matched_features": len(features), "normalization_probes": probes(model, text), "cue_coverage": cue_rows,
            "strongest_wrong_support": [item for item in impacts if item["wrong_minus_gold_gap_change"] > 0][:5],
            "strongest_gold_support": [item for item in reversed(impacts) if item["wrong_minus_gold_gap_change"] < 0][:3]}


def draw_matrix(path, expected_labels, predicted_labels, matrix):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    from matplotlib.colors import to_rgb

    font_path = Path("C:/Windows/Fonts/msyh.ttc")
    if font_path.is_file():
        font_manager.fontManager.addfont(str(font_path))
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=font_path).get_name()
    def display(labels):
        return [LABELS[label] if font_path.is_file() else label or "No features" for label in labels]

    cells = [(i, j, count, expected_labels[i] == predicted_labels[j])
             for i, row in enumerate(matrix) for j, count in enumerate(row)]
    diagonal_max = max(count for _, _, count, correct in cells if correct)
    error_max = max(count for _, _, count, correct in cells if not correct)
    fig, ax = plt.subplots(figsize=(9.4, 7.4), layout="constrained")
    fig.patch.set_facecolor("#ffffff")
    for i, j, count, correct in cells:
        color = to_rgb("#187e83" if correct else "#aa4523")
        strength = (0.26 + 0.74 * count / (diagonal_max if correct else error_max)) if count else 0
        fill = tuple(0.97 * (1 - strength) + channel * strength for channel in color)
        ax.add_patch(plt.Rectangle((j - .5, i - .5), 1, 1, facecolor=fill, ec="white", lw=1.7))
        if count:
            ax.text(j, i, str(count), ha="center", va="center", fontsize=13,
                    color="white" if strength > .78 else "#202f35")
    ax.set(xlim=(-.5, len(predicted_labels) - .5), ylim=(len(expected_labels) - .5, -.5), aspect="equal")
    ax.set_xticks(range(len(predicted_labels)), display(predicted_labels), rotation=42, ha="left")
    ax.set_yticks(range(len(expected_labels)), display(expected_labels))
    ax.tick_params(length=0, pad=8)
    ax.xaxis.tick_top()
    ax.xaxis.set_label_position("top")
    ax.set_xlabel("CPU 首选意图" if font_path.is_file() else "CPU prediction", labelpad=13, color="#43535a")
    ax.set_ylabel("标注意图" if font_path.is_file() else "Expected intent", labelpad=12, color="#43535a")
    for spine in ax.spines.values():
        spine.set_visible(False)
    fig.suptitle("V5 · 96 条新留出样本的意图混淆矩阵" if font_path.is_file() else "V5 intent confusion · 96 holdout requests", fontsize=18)
    fig.savefig(path, dpi=170)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions", required=True, type=Path, help="Directory of the recorded V5 holdout")
    parser.add_argument("--output", required=True, type=Path, help="New audit directory")
    args = parser.parse_args()
    baseline, additions, samples = load_targeted_holdout()
    if json.loads(json.dumps(samples)) != read_rows(args.predictions / "holdout.jsonl"):
        raise ValueError("Holdout differs from the recorded fixture")
    predictions = read_rows(args.predictions / "v5-predictions.jsonl")
    if [r["id"] for r in predictions] != [s["id"] for s in samples]:
        raise ValueError("Prediction alignment failed")
    training = [*baseline, *additions]
    model = train(training)
    df = Counter(piece for sample in training for piece in grams(cpu.normalize_text(sample["text"])))
    corpus = [(row.get("cpu_training_route") or row["expected"]["intents"][0], cpu.normalize_text(row["text"]))
              for row in training]
    counts = Counter((r["expected_intent"], r["selected_intent"]) for r in predictions)
    labels = [label for label in LABELS if any(label in pair for pair in counts)]
    expected_labels = [label for label in labels if any(pair[0] == label for pair in counts)]
    errors = Counter(r["expected_intent"] for r in predictions if r["expected_intent"] != r["selected_intent"])
    pairs = []
    for a, b in combinations([label for label in labels if label], 2):
        total = counts[a, b] + counts[b, a]
        if total:
            pairs.append({"a": a, "b": b, "a_to_b": counts[a, b], "b_to_a": counts[b, a],
                          "pair_errors": total, "all_errors_from_both": errors[a] + errors[b],
                          "share": total / (errors[a] + errors[b])})
    pairs.sort(key=lambda pair: pair["pair_errors"], reverse=True)
    cases = []
    for sample, row in zip(samples, predictions, strict=True):
        gold, predicted = row["expected_intent"], row["selected_intent"]
        features = model._features(cpu.normalize_text(sample["text"]))
        if (rank(model, features)[0][1] if features else None) != predicted:
            raise ValueError(f"Recreated V5 model differs for {row['id']}")
        if gold != predicted:
            key = row["id"].removeprefix("holdout-focus5-holdout-")
            details = inspect_case(model, df, corpus, sample["text"], gold, predicted, CUES[key])
            cases.append({"id": row["id"], "text": sample["text"], "expected": gold,
                          "predicted": predicted, "actual_local_source": row["actual_local_source"], **details})
    args.output.mkdir(parents=True, exist_ok=False)
    matrix = [[counts[a, b] for b in labels] for a in expected_labels]
    with (args.output / "confusion-matrix.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["expected / predicted", *[label or "no_features" for label in labels]])
        for label, row in zip(expected_labels, matrix, strict=True):
            writer.writerow([label, *row])
    result = {"samples": len(samples), "error_count": len(cases), "training_count": len(training),
              "pairs": pairs, "errors_by_expected": errors, "cases": cases}
    (args.output / "feature-audit.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    draw_matrix(args.output / "confusion-matrix.png", expected_labels, labels, matrix)
    print(json.dumps({key: value for key, value in result.items() if key != "cases"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
