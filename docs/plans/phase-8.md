# 阶段 8 规划 — 知识图谱 v2

**日期**：2026-09-13
**Planner**：Codex（主 agent）
**状态**：已完成（2026-09-13）

## 前置条件

- 阶段 7 已完成，Qdrant dense + BM25 混合检索可用。
- 旧 Neo4j 图谱由用户在 Neo4j Console 手动清空，本阶段不实现自动清库脚本。
- 现有 Qdrant 数据和 `uploads/` 文件保留。
- 现有论文在 Neo4j 清空后允许进入纯向量检索模式，新上传论文按新 schema 写入图谱。

## 本阶段目标

解决当前单篇论文图谱节点过多的问题，建立紧凑、可解释、适合后续推荐 Agent 使用的知识图谱。

本阶段只处理图谱结构和标签提取，不实现实验建议工作台和会话记忆。

## Schema v2

保留节点：

```text
Paper
Direction
Method
```

删除节点：

```text
Dataset
Innovation
Result
```

保留关系：

```text
Paper -[:BELONGS_TO]-> Direction
Paper -[:PROPOSES]-> Method
Paper -[:COMPARES_WITH]-> Method
Method -[:IMPROVES_ON]-> Method
```

删除关系：

```text
EVALUATED_ON
ON_DATASET
HAS_INNOVATION
ACHIEVES
```

Paper 属性扩展：

```text
raw_keywords: list[str]
directions: list[str]
proposed_methods: list[str]
compared_methods: list[str]
innovations: list[str]
datasets: list[str]
result_summaries: list[str]
method_improvements: list[dict]
```

`result_summaries` 使用可读字符串表示，例如：

```text
WMT14 | BLEU | 28.4
SQuAD v2 | F1 | 91.2
```

Dataset、Innovation、Result 不再创建节点，但信息继续保存在 Paper 属性和推荐上下文中。

## 数量约束

```text
Direction：最多 5 个，依据论文关键词动态决定
proposed_methods：最多 3 个
compared_methods：最多 1 个
Method 节点总数：最多 4 个
method_improvements：最多 2 条
```

`IMPROVES_ON` 只在 improved method 和 baseline method 都进入最终 Method 节点集合时写入；否则将改进描述保留在 Paper 属性中。

## Direction 提取逻辑

```text
1. 优先读取论文自带的 Keywords / Index Terms。
2. 使用 title + abstract + author keywords 做 LLM 归并。
3. 通过 canonical alias map 统一同义名称。
4. 最多保留 5 个方向。
5. 没有关键词或正文证据支持的方向不进入图谱。
6. Paper.raw_keywords 和 Paper.directions 保留用于溯源。
```

需要处理的典型别名示例：

```text
NLP -> Natural Language Processing
LLM -> Large Language Models
Inference Acceleration -> Efficient Inference
```

## Method 提取逻辑

采用两阶段提取，避免每个 chunk 直接产生图谱节点：

```text
阶段 A：chunk 候选提取
  每个 chunk 输出候选：
    name
    role: proposed | baseline | related
    evidence
    confidence

阶段 B：全文级 LLM 归并
  输入：
    title
    abstract
    所有候选方法
    候选证据
  输出：
    最多 3 个 proposed_methods
    最多 1 个 compared_methods
    最多 2 条 method_improvements

阶段 C：代码硬约束
  去空格
  大小写归一化
  常见别名归并
  置信度过滤
  数量截断
```

最终进入图谱的方法优先满足论文核心贡献和实验关系，不把泛化词作为 Method 节点。

## 后端任务

| 文件 | 任务 |
|---|---|
| `backend/app/models/schema.py` | 更新 NodeLabel 和 RelationType，删除废弃枚举 |
| `backend/app/models/paper.py` | 扩展 TagSet 字段，增加 raw_keywords、result_summaries |
| `backend/app/prompts/tag_extraction.py` | 更新候选方法提取和全文归并 prompt |
| `backend/app/services/entity_canonicalization.py` | 新增 Direction 和 Method 别名归一化 |
| `backend/app/services/tag_extractor.py` | 实现两阶段提取、全文归并和数量硬约束 |
| `backend/app/services/graph_store.py` | 按新 schema 写入 Paper、Direction、Method 和关系属性 |
| `backend/app/routers/graph.py` | 返回新子图结构和 Method 引用次数 |
| `backend/app/routers/recommendations.py` | Neo4j 为空时降级为 Qdrant 文本上下文 |
| `backend/tests/test_tag_extraction.py` | 增加数量、别名和全文归并测试 |
| `backend/tests/test_graph_store.py` | 更新 schema 写入查询测试 |
| `backend/tests/test_graph_api.py` | 更新子图和降级行为测试 |
| `backend/tests/test_recommendation_api.py` | 增加无图谱上下文测试 |

## API 契约

`GET /api/graph/subgraph/{paper_id}` 保持原有顶层结构，但边类型只来自新 schema：

```json
{
  "paper": {
    "paper_id": "1706.03762",
    "title": "Attention Is All You Need",
    "directions": ["Natural Language Processing"],
    "proposed_methods": ["Transformer"],
    "compared_methods": ["LSTM"],
    "datasets": ["WMT14"],
    "result_summaries": ["WMT14 | BLEU | 28.4"]
  },
  "edges": [
    {
      "type": "BELONGS_TO",
      "target": {"name": "Natural Language Processing"}
    },
    {
      "type": "PROPOSES",
      "target": {
        "name": "Transformer",
        "paper_count": 12
      }
    }
  ]
}
```

Method 节点增加 `paper_count` 字段，表示该 Method 被多少篇论文引用。推荐上下文中图谱缺失时不再返回 404，而是使用 Qdrant 的 title 和 abstract 作为来源依据，并标记 `graph_context_available = false`。

## 前端任务

| 文件 | 任务 |
|---|---|
| `frontend/src/types.ts` | 同步新 Paper 属性、边类型和 Method 引用次数字段 |
| `frontend/src/components/GraphPanel.tsx` | 删除旧关系颜色，展示 Method 引用次数，优化单论文布局 |
| `frontend/src/components/PaperDetailPanel.tsx` | 展示 datasets、result_summaries 和 innovations |
| `frontend/e2e/app.spec.ts` | 更新图谱和论文详情断言 |

图谱页面继续采用单论文视图，不默认加载全局多论文网络。Method 节点显示被其他论文引用的次数，后续如需跨论文网络再增加独立入口。

## 实现顺序

1. 更新 schema 枚举和 Pydantic 模型。
2. 新增实体归一化模块。
3. 改写标签提取服务和 prompt。
4. 改写 GraphStore 写入和查询逻辑。
5. 增加推荐接口的纯向量降级。
6. 更新前端类型、图谱和论文详情。
7. 更新后端测试、前端测试和阶段总结。

## 验证标准

- 单篇论文最多写入 5 个 Direction 和 4 个 Method。
- proposed_methods 不超过 3 个，compared_methods 不超过 1 个。
- 不再创建 Dataset、Innovation、Result 节点。
- Method 别名可以归并到同一节点。
- `IMPROVES_ON` 不会引用未进入最终方法集合的节点。
- Neo4j 为空时推荐接口仍可使用 Qdrant 文本上下文。
- `python -m pytest` 相关测试通过。
- `npm run build` 通过。

## 不涉及内容

- 不自动清空 Neo4j。
- 不自动重建旧论文图谱。
- 不重新上传或重新索引 Qdrant 中的旧论文。
- 不实现实验建议会话记忆。
- 不实现全局研究画像页面。

## 阶段完成条件

1. 新图谱 schema 已实现并完成针对性测试。
2. 旧图谱节点类型不再由新代码写入。
3. 推荐接口在图谱缺失时可用。
4. 前端构建和相关 E2E 通过。
5. 无未解决 P0/P1。
6. 完成 `docs/phases/phase-8.md` 阶段总结。
