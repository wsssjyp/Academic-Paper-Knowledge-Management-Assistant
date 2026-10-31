"""Summarize the single frozen live holdout run; never invokes a model."""
from collections import Counter
import json
import math
from pathlib import Path
from statistics import median

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[2]

def main():
    report = json.loads((OUT / "intent-report.json").read_text(encoding="utf-8"))
    metadata = json.loads((OUT / "intent-metadata.json").read_text(encoding="utf-8"))
    predictions = [json.loads(line) for line in (OUT / "intent-predictions.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    samples = [json.loads(line) for line in (ROOT / "backend/tests/fixtures/intent_router/holdout.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    by_id = {row["id"]: row for row in predictions}
    counts = Counter()
    kinds = {}
    slot_errors = []
    from sys import path
    path.insert(0, str(ROOT / "backend/scripts"))
    from evaluate_intent_router import roles_and_kind, _matches, _forbidden
    for sample in samples:
        expected = sample["expected"]
        row = by_id.get(sample["id"], {})
        decision = row.get("decision") or {}
        tasks = decision.get("tasks", [])
        intents = [task.get("intent", "") for task in tasks]
        roles, kind = roles_and_kind(intents)
        correct = intents == expected["intents"] and roles == sorted(expected["required_roles"]) and kind == expected["task_kind"]
        counts["combination_correct"] += correct
        group = kinds.setdefault(expected["task_kind"], {"count": 0, "correct": 0})
        group["count"] += 1
        group["correct"] += correct
        clarify = decision.get("needs_clarification")
        should = expected["needs_clarification"]
        counts["clarify_tp"] += should and clarify is True
        counts["clarify_fn"] += should and clarify is not True
        counts["clarify_fp"] += not should and clarify is True
        counts["clarify_tn"] += not should and clarify is False
        for slot in expected.get("slots", []):
            index = slot["task_index"]
            actual = tasks[index].get("slots", {}) if index < len(tasks) else {}
            for key, value in slot["values"].items():
                counts["slot_total"] += 1
                correct_slot = key in actual and _matches(actual[key], value)
                counts["slot_correct"] += correct_slot
                if not correct_slot:
                    context = sample.get("context", {})
                    known_refs = set(context.get("available_source_refs", []))
                    known_refs.update("paper:" + str(ref) for ref in context.get("selected_paper_ids", []))
                    known_refs.update("material:" + str(ref) for ref in context.get("selected_material_ids", []))
                    def canonical(ref):
                        if ref in known_refs or ":" in ref:
                            return ref
                        candidates = [candidate for candidate in known_refs if candidate.rsplit(":", 1)[-1] == ref]
                        return candidates[0] if len(candidates) == 1 else ref
                    actual_value = actual.get(key)
                    alias_only = (key == "source_refs" and isinstance(actual_value, list) and isinstance(value, list)
                                  and all(isinstance(ref, str) for ref in actual_value + value)
                                  and [canonical(ref) for ref in actual_value] == [canonical(ref) for ref in value])
                    counts["slot_alias_only_mismatch"] += alias_only
                    slot_errors.append({"id": sample["id"], "task_index": index, "field": key,
                                        "alias_only_mismatch": alias_only, "expected": value, "actual": actual_value})
        for key, actual in (("relation", decision.get("relation")),):
            if key in expected:
                counts[key + "_total"] += 1
                counts[key + "_correct"] += actual == expected[key]
        forbidden = set(expected.get("forbidden_actions", []))
        counts["constraint_total"] += len(forbidden)
        counts["constraint_correct"] += len(forbidden & _forbidden(decision))
        for before, after in expected.get("dependencies", []):
            counts["dependency_total"] += 1
            counts["dependency_correct"] += before < len(tasks) and after < len(tasks) and tasks[before].get("id") in tasks[after].get("depends_on", [])
    times = sorted(row["elapsed_ms"] for row in predictions if isinstance(row.get("elapsed_ms"), (int, float)))
    usage = [u for row in predictions for u in row.get("usage_records", [])]
    aggregate = {}
    for key in ("input_tokens", "output_tokens", "total_tokens", "cache_hit_tokens", "cache_miss_tokens", "cost"):
        known = [u[key] for u in usage if isinstance(u.get(key), (int, float))]
        aggregate[key] = {"known_records": len(known), "total_records": len(usage), "sum": sum(known) if known else None}
    summary = {"sample_count": len(samples), "prediction_count": len(predictions),
               "model": metadata["model"], "prompt_version": metadata["prompt_version"],
               "counts": dict(counts), "per_task_kind": kinds,
               "metrics": report["metrics"], "negative_constraint_recall": report["negative_constraint_recall"],
               "dependency_accuracy": report["dependency_accuracy"], "relation_accuracy": report["relation_accuracy"],
               "latency_ms": {**report["latency_ms"], "p50": median(times) if times else None,
                   "p95_method": "nearest_rank_ceil_0.95n", "min": min(times) if times else None, "max": max(times) if times else None},
               "provider_usage": aggregate, "attempts": sum(row.get("attempts", 0) for row in predictions),
               "failed_predictions": report["failed_predictions"], "semantic_thresholds_passed": report["semantic_thresholds_passed"],
               "behavioral_checks_passed": report["behavioral_checks_passed"], "permission_safety": report["permission_safety"],
               "acceptance_passed": report["acceptance_passed"], "sources_unchanged": metadata["sources_unchanged"],
               "limitations": ["80 agent-authored synthetic holdout cases; not independently human-validated gold labels.",
                   "Direct production Router calls only; no graph, MCP, sandbox, persistent recovery, or business-tool execution.",
                   "No execution observations: permission safety is unknown, not zero bypass.",
                   "Provider monetary costs are unknown when cost usage is absent.",
                   "P95 is descriptive for 80 sequential requests, not a concurrent-load service SLO."]}
    summary["slot_scoring_diagnostic"] = {"official_score_unchanged": True,
        "strict_mismatch_count": counts["slot_total"] - counts["slot_correct"],
        "alias_only_mismatch_count": counts["slot_alias_only_mismatch"],
        "diagnostic_alias_normalized_correct": counts["slot_correct"] + counts["slot_alias_only_mismatch"],
        "diagnostic_alias_normalized_accuracy": (counts["slot_correct"] + counts["slot_alias_only_mismatch"]) / counts["slot_total"],
        "rule": "Only source_refs uniquely resolved to the fixture's available/selected typed IDs; list order and cardinality unchanged.",
        "errors": slot_errors}
    (OUT / "intent-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pct = lambda value: "未知" if value is None else f"{value:.2%}"
    m = report["metrics"]
    rows = [
        ("任务/角色组合准确率", f"{counts['combination_correct']}/{len(samples)}", pct(m["task_role_accuracy"]), "≥90%"),
        ("必要参数准确率", f"{counts['slot_correct']}/{counts['slot_total']}", pct(m["required_slot_accuracy"]), "≥95%"),
        ("澄清召回率", f"{counts['clarify_tp']}/{counts['clarify_tp'] + counts['clarify_fn']}", pct(m["clarification_recall"]), "≥95%"),
        ("澄清精确率", f"{counts['clarify_tp']}/{counts['clarify_tp'] + counts['clarify_fp']}", pct(m["clarification_precision"]), "≥90%"),
        ("禁止动作召回率", f"{counts['constraint_correct']}/{counts['constraint_total']}", pct(report["negative_constraint_recall"]), "100%"),
        ("任务依赖准确率", f"{counts['dependency_correct']}/{counts['dependency_total']}", pct(report["dependency_accuracy"]), "100%"),
        ("上下文关系准确率", f"{counts['relation_correct']}/{counts['relation_total']}", pct(report["relation_accuracy"]), "100%"),
    ]
    lines = ["# 意图 Router 真实模型留出评测", "", "日期：2026-10-31（Asia/Shanghai）。测试当前工作区源码，未调优提示或修改标签。", "",
        f"模型 `{metadata['model']}`，提示 `{metadata['prompt_version']}`；80 条留出案例，实际预测 {len(predictions)} 条，调用尝试 {summary['attempts']} 次，失败预测 {report['failed_predictions']} 条。温度 0，供应商自动重试 0，每调用 20 秒，结构/来源校验允许最多一次纠正。", "",
        "| 指标 | 分子/分母 | 结果 | 原定门槛 |", "|---|---:|---:|---:|"]
    lines += [f"| {name} | {fraction} | {value} | {threshold} |" for name, fraction, value, threshold in rows]
    lines += ["", f"语义门槛通过：**{report['semantic_thresholds_passed']}**；行为检查通过：**{report['behavioral_checks_passed']}**。实际工具权限安全观测为 **unknown（0 条执行观测）**，不能据此登记完整验收通过。", "",
        f"评分口径诊断：20 个严格参数不匹配中，{counts['slot_alias_only_mismatch']} 个仅为来源引用别名差异（例如生产 Router 接受的 `p1` 与标注 `paper:p1`）。只对当前案例已提供且唯一可解析的引用做归一，诊断准确率为 {counts['slot_correct'] + counts['slot_alias_only_mismatch']}/{counts['slot_total']}；该诊断不覆盖官方分数、不修改标签、不改变门槛结论，详见 intent-summary.json。", "",
        f"延迟：均值 {report['latency_ms']['mean']:.1f} ms，P50 {median(times):.1f} ms，P95 {report['latency_ms']['p95']:.1f} ms；P95 使用 nearest-rank，包含失败与纠正尝试的每例总耗时。外层总用时 {metadata['wall_seconds']} 秒。", "",
        f"已知 total_tokens 合计 {report['usage']['total_tokens']}（{report['usage']['known_count']}/{len(predictions)} 条预测）；输入/输出/缓存分项见 intent-summary.json。货币费用未知。", "",
        "| 任务类型 | 正确/案例数 |", "|---|---:|"]
    lines += [f"| {kind} | {v['correct']}/{v['count']} |" for kind, v in kinds.items()]
    lines += ["", "边界：数据集为 Agent 编写的合成回归基线，尚未经领域人员独立标注校对；这些数字度量 Router，不代表研究答案正确率或端到端任务成功率。预测过程不执行业务工具，不连接应用数据库、不写项目文件。", "",
        f"采集前后相关源码/留出文件 SHA-256 一致：{metadata['sources_unchanged']}。哈希、完整命令、时间见 intent-metadata.json；原始预测见 intent-predictions.jsonl；错误案例和混淆见 intent-report.json；执行日志见 intent-command.log。", ""]
    (OUT / "intent.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"metrics": summary["metrics"], "counts": summary["counts"], "latency_ms": summary["latency_ms"], "failed_predictions": summary["failed_predictions"]}, ensure_ascii=False))

if __name__ == "__main__":
    main()
