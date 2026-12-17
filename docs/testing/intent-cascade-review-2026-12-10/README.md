# 低置信度训练补充与标注复核

以 [V2 的测试结果](../intent-cascade-v2-2026-12-10/README.md) 为起点，新增七组 56 条训练变体。V3 共 1,376 条训练数据，40 条校准数据沿用 V2。这 60 条请求曾用来定位漏接与错例，V3 将其作为回归集。 [补充数据与标注改动](../../../backend/tests/fixtures/intent_router/cascade_review_v3.py)

| 训练组 | 条数 | 分类标签 |
|---|---:|---|
| 先检索再写作 | 8 | CPU 交给上下文 Router，保留业务层任务序列 |
| 润色给定学术句子 | 8 | `revise_text` |
| 解读剪枝、蒸馏或量化后的性能权衡 | 8 | `interpret_results` |
| 依赖前文的继续请求 | 8 | CPU 交给上下文 Router |
| 阅读或总结选定项目资料 | 8 | `read_sources` |
| 只给篇数的论文检索 | 8 | `retrieve_sources`，主题仍由槽位校验确认 |
| 为具体论文起草讨论部分 | 8 | `draft_text` |

中文和英文各 28 条。复合任务和依赖上下文的继续请求使用 CPU 的 `fallback` 训练类别，该类别的候选交给大模型。来源是否已选和检索主题是否齐全由当前运行上下文与槽位检查决定。 [训练逻辑](../../../backend/scripts/train_intent_cpu.py) · [CPU 路由](../../../backend/app/agent/intent/cpu.py)

## 标注修订

| 请求 | 当前样本上下文 | 修订后的预期 |
|---|---|---|
| 帮我概括已选材料 | 唯一已选来源是 `paper:p1` | 泛称「材料」可指这篇论文，使用 `paper:p1` 可通过，且无需追问 |
| 给我的图聚类论文起草讨论部分 | 没有可用论文、项目材料或实验结果 | 允许通过追问补充方法和结论，样本标为需要澄清 |

原来的写作任务和阅读任务标签保留，修订仅影响上面两条的澄清或来源评分。指名「项目材料」的另一条样本沿用原标注。 [修订后样本](holdout.jsonl) · [V2 原样本](../intent-cascade-v2-2026-12-10/holdout.jsonl) · [原始模型输出](../intent-cascade-v2-2026-12-10/model-predictions.jsonl)

## 回归结果

| 口径 | 本地命中 | 本地误接收 | 最终与标注不符 |
|---|---:|---:|---:|
| V2 原始评分 | 27/60 | 0/27 | 4/60 |
| V2 输出按复核标签重评 | 27/60 | 0/27 | 2/60 |
| V3 权重与默认阈值 | 26/60 | 0/26 | 2/60 |
| V3 权重与校准候选阈值 | 27/60 | 0/27 | 2/60 |

沿用同一批 V2 大模型输出。4 条降为 2 条来自标签修订，剩余错例是单篇论文比较时漏问、复合请求漏拆写作。V3 默认阈值下，英文概念题 `What is curriculum learning?` 从 CPU 转给大模型。校准集选出的候选阈值 `0.40 / 0.30 / 0.06` 恢复了同集的一条命中，运行时仍使用 `0.55 / 0.50 / 0.12`。 [回归详情](report.json)

从 `backend` 复跑可使用已有的预测文件。对照脚本会核对请求 ID、原文、上下文及顺序。

```powershell
python scripts/benchmark_intent_cascade.py --dataset v3 --recorded-model ../docs/testing/intent-cascade-v2-2026-12-10 --output intent-review-v3-replay
```
