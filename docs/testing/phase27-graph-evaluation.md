# 阶段 27 GraphRAG 检索对照评测

2026-11-27 补充：`--output <report.json>` 将报告与服务日志分开保存。开发检索报告不等于正式验收。正式运行须增加 `--formal --review-file <review.json>`；缺少独立留出集复评、逐题评分指引、匹配的数据集哈希或当前证据哈希时，在检索前拒绝。`phase27-development60-review.json` 是待复评的开发材料，不能改成留出集冒充独立样本。当前完整边界与结果见 [第三轮报告](phase27-round3-2026-11-27.md)。

在隔离环境中固定论文快照、Qdrant 索引、Embedding 配置和 Neo4j 版本。从 backend 目录运行以下命令，保留题级 JSON 报告。

```powershell
python -m app.maintenance.graph_eval <cases.json> --generation <graph-version> --top-k 16
```

输入用 UTF-8 JSON，`corpus_snapshot` 填写可追溯的快照名称。下面仅展示字段格式，请将示例 ID 替换为该快照中的真实标识。

```json
{
  "corpus_snapshot": "phase27-isolated-snapshot",
  "cases": [
    {
      "id": "lineage-01",
      "category": "lineage",
      "query": "这篇论文提出的方法沿用了哪些基线？",
      "anchor_paper_id": "paper-id",
      "evidence_ids": ["chunk-id"]
    }
  ]
}
```

问题按方法演进、实验对比、研究关联、普通事实、无答案或歧义冲突分类，对应 `lineage`、`comparison`、`related`、`fact`、`unanswerable`。前两类注明起点论文。评审者提前标出必要原文片段，核对片段归属、修订和判断依据。无答案题可以使用空证据列表，这类题没有召回分数，仍需人工评判系统是否妥善表达证据不足。正式对照按计划准备至少 60 题，脚本会报告各类缺口。

两组共用一次 Qdrant 召回。图检索组从相同候选扩展，在方法演进和实验对比题使用给定起点调用相应图查询，并优先保留这些专项证据。两组最多计入相同数量的去重片段。报告记录分题召回、漏掉的证据、分类平均召回、p95 时延、故障、降级、版本和输入指纹。语料中找不到标注片段或起点时，评测立即停止。

这是检索层对照。端到端答案正确性、引用支持率、并发性能及仅图消融按阶段计划另测。采用同一快照、问题集、模型配置和上下文预算记录题级答案，评审者逐条核对具体结论、引用及实验可比性。真实问题集与实测结果尚未登记。

## 多论文与跨论文题（2026-11-27）

新增 [12 题专项集](phase27-crosspaper12-dataset.json)及[逐题来源/评分指引](phase27-crosspaper12-review.json)。与原有 60 题合并为 [72 题开发集](phase27-development72-dataset.json)，对应[复评材料](phase27-development72-review.json)。原 60 题及既有结果保留。

| 类型 | 数量 | 重点 |
|---|---:|---|
| 多论文对比 | 4 | VOC 数值、类别划分、训练协议、分割与生成指标的可比性 |
| 跨论文综合 | 4 | 预训练依赖、区域组件、CLIP 适配路线及三篇论文的研究用途 |
| 跨论文关系追溯 | 2 | 共享 CLIP 基座的关系桥、MaskCLIP/MaskCLIP+ 版本边界 |
| 跨论文证据边界 | 2 | 免额外训练与无预训练的区别、跨任务替换损失的未验证假设 |

11 题要求两篇不同论文，1 题要求三篇论文。每个必要来源都有独立页码、定位摘录和内容哈希。综述在同一页讨论多个方法仍属于单论文证据；两篇都提到 CLIP 只支持共享基座，不能推导互相继承或性能优越。

题目新增 `reasoning_type` 和 `required_paper_ids`。跨论文题必须声明至少两篇必要论文；运行时用 PostgreSQL 中片段的实际归属校验标注，不根据片段 ID 的前缀猜测论文。`required_paper_ids` 只用于校验和评分，不传入检索；推荐 `--query-only` 防止提供标注起点。

```powershell
# 先在隔离服务配置中运行；这里不提供原应用数据库连接。
python -m app.maintenance.graph_eval ../docs/testing/phase27-crosspaper12-dataset.json --generation quality --top-k 4 --query-only --output ../docs/testing/phase27-crosspaper12-results.json
```

除片段 Recall 外，逐题报告增加：

- `paper_coverage_recall`：必要论文覆盖比例。
- `all_required_papers_retrieved`：所有必要论文是否至少各召回一段。
- `complete_evidence`：全部标注的必要片段是否齐全。同样找到了两篇论文，但漏掉条件说明页，仍不能通过这一项。

汇总分别给出 `multi_document` 和四种题型的完整论文/完整证据召回率。失败题计入这两种完整率的分母，不能只汇总成功题。找到两篇的无关段落不等于答案正确，后续答案复评仍须逐条核实具体主张、各篇必要引用、条件差异及证据缺口。

题集创建时已生成并校验实际 PDF 来源，23 项定向测试通过。随后按用户要求完成这 12 题的真实隔离检索和模型回答测试，详见 [实测报告](phase27-crosspaper12-results-2026-11-27.md)：两组片段 Recall@4 均为51.39%，7题图扩展降级，尚无图增益。题目仍来自已用于开发的三篇论文，独立复评状态为 pending、held_out=false，不能用于正式独立验收。新增元数据参与规范化数据集指纹；新 72 题应使用配套复评文件，不复用旧 60 题复评指纹。

生成器默认输出 72 题及 12 题专项集；如果已有不同内容的文件则拒绝覆盖，以保护复评修改。需要生成新版本时选用新的输出目录：

```powershell
python -m scripts.phase27_review_set --workspace .. --output-dir <new-review-directory>
```
