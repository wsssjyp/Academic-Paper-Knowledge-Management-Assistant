# 跨论文 GraphRAG 开发验证

日期 2026-11-27。使用隔离的 `phase27_quality` 语料、PostgreSQL 16、Qdrant BM25、Neo4j `quality` 读版本、Qwen rerank 和 DeepSeek 回答模型。

## 离线回归

102 项定向测试通过。追加重发已关闭工具的回归后，35 项专项测试通过，两批有重叠。第 3 题回放实际冻结排名，图融合后的旧 Top-4 缺少 `survey:p02`。开启证据保护后保留综述定义，并把尚未召回的训练设置标为缺失。测试还覆盖三篇论文、冲突两侧、图不可用、预算耗尽、补查轮数、跨论文归属及实际可见引文校验。

真实片段定向探针从 `regional:p05` 定位 Pascal VOC 2012、Pascal Context 和 COCO-Stuff 164K 的 40K、40K、80K 训练迭代，从 `survey:p02` 定位通过修改推理管线免去额外训练的定义。

## 对照设置

四组使用同一批问题、同一检索模式和 rerank 配置。模型只从原问题及当前论文目录生成检索需求。标注论文 ID、片段 ID 和标准答案用于评分。各组最多向回答模型提供四段原文，总文本预算 3200 字符。共享首轮查询和模型结果在组间回放，p95 使用各阶段实测耗时，排除共享规划和评分时间。逐题报告记录查询、候选排名、最终可见文本、模型引用和初评分。

原文语义评分为模型初筛。开发评分表尚无已接受的独立人工复评项，因此未用其中的标注片段生成回因对照回答。

```powershell
python -m scripts.phase27_crosspaper_ablation ../docs/testing/phase27-crosspaper12-dataset.json ../docs/testing/phase27-crosspaper12-review.json --output ../docs/testing/phase27-crosspaper12-ablation-2026-11-27.json
```

从 `backend` 运行，隔离进程配置 `CROSSPAPER_EVIDENCE_ENABLED=true`、`RETRIEVAL_MODE=sparse_only`、`GRAPH_RAG_MODE=on` 和相同的 rerank 参数。

## 十二题结果

| 方案 | 必要论文齐全 | 金标片段齐全 | 平均 Recall@4 | 通过 / 部分 / 失败 | 查询 / 核验 / 回答调用 | p95 |
|---|---:|---:|---:|---:|---:|---:|
| 现有检索 | 7/12 | 5/12 | 66.7% | 3 / 9 / 0 | 12 / 0 / 21 | 12.9 秒 |
| 仅按需求检索与保护 | 12/12 | 9/12 | 84.7% | 5 / 7 / 0 | 43 / 12 / 24 | 71.0 秒 |
| 仅补查 | 10/12 | 5/12 | 72.2% | 5 / 6 / 1 | 34 / 25 / 20 | 91.7 秒 |
| 联合 | 12/12 | 9/12 | 84.7% | 5 / 7 / 0 | 50 / 17 / 23 | 97.5 秒 |

四组论文检索的 embedding 调用均为 0，rerank 调用数与查询数相同。模型初评的错误来源归属四组均为 0。开发集四道跨论文比较题的通过数由现有检索的 1/4 提高到联合组的 2/4。本轮联合组与仅按需求选择组的完整片段题数相同，额外补查增加了 7 次查询和 26.5 秒 p95。[逐题结果](phase27-crosspaper12-ablation-2026-11-27.json)

第 3 题的现有检索和仅补查组获评部分通过。另两组回答引用 `regional:p05` 的 40K、40K、80K 训练设置和 `survey:p02` 的免额外训练定义，获评通过。联合组该题同时记录了 `assessment_invalid`，同类停止共出现 5 次。冻结回放和定向探针验证了证据保护及原文定位，真实应用还需通过结构化审核交付。

## 应用验收

比较题和方法桥接题均走了真实主 Agent、持久资料 Agent、PostgreSQL 和 HTTP MCP。两题均获得了受约束的检索回执，均在发布最终回答前触发主 Run 的模型迭代上限。比较题另有一次资料子任务触发时间上限。桥接题记录了补查，未形成经原文验证的桥接查询。测试使用 ASGI 客户端访问认证 API，关闭上下文治理、意图路由及模型账本，沿用 Run 本地预算。[比较题记录](phase27-crosspaper-comparison-agent-2026-11-27.json) · [桥接题记录](phase27-crosspaper-bridge-agent-2026-11-27.json)

实际交付的预算问题和独立留出集复核均为启用阻塞项。跨论文策略默认关闭。隔离 PostgreSQL、Neo4j 和 Qdrant 容器已停止，试验数据和逐题报告保留。
