# 阶段 8 完成总结 — 知识图谱 v2

**完成日期**：2026-09-13

**Planner**：`docs/plans/phase-8.md`

## 阶段概述

本阶段将论文图谱从多个细粒度实体节点收紧为 `Paper`、`Direction`、`Method` 三类节点，只保留 `BELONGS_TO`、`PROPOSES`、`COMPARES_WITH`、`IMPROVES_ON` 四类关系。Dataset、Innovation、Result 不再创建节点，统一保存在 Paper 属性中，减少单篇论文节点数量并保留推荐时所需的可读上下文。

标签提取改为 chunk 候选方法提取、全文级 LLM 归并、代码硬约束三阶段流程。Direction 优先使用论文 Keywords/Index Terms，并通过 canonical alias map 统一名称；Method 使用角色、证据和置信度过滤，最多写入 3 个 proposed methods、1 个 compared method，总 Method 节点不超过 4 个。

推荐接口在 Neo4j 缺少论文上下文时使用 Qdrant 的 title 和 abstract 构造纯向量上下文，并返回 `graph_context_available=false`。论文列表接口同时回传新的 nested tags，保证前端刷新后仍能展示对比方法、创新点和结果摘要。

## 实际实现的文件清单

| 文件 | 说明 | 与规划差异 |
|---|---|---|
| `backend/app/models/schema.py` | Graph v2 节点和关系枚举 | 无 |
| `backend/app/models/paper.py` | TagSet 增加 raw_keywords/result_summaries，保留 results 兼容读取 | 无 |
| `backend/app/models/recommendation.py` | 增加 abstract、graph_context_available、retrieval_context | 计划未单列，但为图谱缺失降级契约所需 |
| `backend/app/prompts/tag_extraction.py` | chunk 候选提取和全文归并 prompt | 无 |
| `backend/app/services/entity_canonicalization.py` | 新增 Direction/Method 别名、去重和泛化 Method 过滤 | 无 |
| `backend/app/services/tag_extractor.py` | 实现两阶段提取、全文归并和数量硬约束 | 无 |
| `backend/app/services/graph_store.py` | Graph v2 写入、查询、Method paper_count、JSON 存储 improvements | method_improvements 以 JSON 字符串持久化，API 层还原为 list[dict] |
| `backend/app/services/vector_store.py` | Qdrant payload、检索结果和 RRF 输出保留 abstract | 计划未单列，但为推荐降级所需 |
| `backend/app/routers/graph.py` | 新子图契约说明和返回 | 无 |
| `backend/app/routers/recommendations.py` | Neo4j 缺失时使用 Qdrant 文本上下文降级 | 无 |
| `backend/app/routers/papers.py` / `graph_store.py` | GET /api/papers 回传 nested tags | 计划未单列，但为前端刷新后的论文详情数据完整性所需 |
| `backend/tests/test_tag_extraction.py` | 数量、别名、归并、泛化词和 malformed JSON 测试 | 无 |
| `backend/tests/test_entity_canonicalization.py` | 新增 canonicalization 测试 | 无 |
| `backend/tests/test_graph_store.py` | v2 写入、旧节点/旧关系、paper_count、JSON 持久化测试 | 无 |
| `backend/tests/test_graph_api.py` | 新子图和论文列表字段测试 | 无 |
| `backend/tests/test_recommendation_api.py` | 图谱缺失时纯向量降级测试 | 无 |
| `backend/tests/test_vector_store.py` | Qdrant abstract 保留测试 | 无 |
| `frontend/src/types.ts` | 同步 Graph v2、TagSet 和 RecommendationSource 类型 | 无 |
| `frontend/src/components/GraphPanel.tsx` | 新关系、Method paper_count 和紧凑布局 | 无 |
| `frontend/src/components/PaperDetailPanel.tsx` | 展示 compared_methods、innovations、result_summaries | 无 |
| `frontend/e2e/app.spec.ts` | mock Graph v2 数据和详情/图谱断言 | 无 |
| `README.md` / `AGENTS.md` | 更新图谱说明和阶段状态 | 无 |

## 偏离规划的地方

- `method_improvements` 在 Neo4j 中不能作为 `list[dict]` property 写入，实际以 JSON 字符串持久化，读取 API 时还原为 `list[dict]`，对外结构不变。
- `vector_store.py` 和 `GET /api/papers` 的 tags 回传属于计划表外的必要集成改动，否则推荐降级和前端刷新后的论文详情无法获得新字段。
- 保留旧 `TagSet.results` 字段用于读取历史数据，但 GraphStore 不再为 results 创建 Result 节点，新写入使用 `result_summaries`。
- Playwright 断言在单 worker 下全部通过，但当前 Windows/Edge 环境在测试完成后存在进程/WebServer 清理挂起；默认多 worker 命令未完整退出。

## 遗留问题

| 级别 | 描述 | 责任角色 |
|---|---|---|
| P3 | 泛化 Method denylist 对 `Artificial Intelligence (AI)`、`Neural Network (NN)` 等带括号缩写的变体仍可能漏过滤 | Backend |
| P2 | 真实 Neo4j 未在当前环境启动，Verification 仍以 FakeSession/query-string 测试覆盖，未执行真实 Cypher 计划和结果验证 | Backend |
| P2 | Playwright 在 Windows/Edge 环境存在测试后进程退出阻塞，需要在 CI 或清理进程后复验默认 E2E 命令 | Frontend |

## 下一阶段就绪状态

Phase 9 所需的 `result_summaries`、`graph_context_available` 和无图谱纯向量降级契约已经稳定，可以开始实验建议工作台与上下文记忆实现。真实 Neo4j 集成验证仍建议在后续阶段开始前补齐。

## 验证结果

- 后端完整测试：`61 passed, 2 skipped, 5 warnings`
  - `python -m pytest tests -q -p no:langsmith -p no:cacheprovider --disable-warnings`
- 后端 Phase 8 相关测试：`35 passed, 5 warnings`
- 前端构建：`npm run build` 通过
- 前端 E2E 断言：3 个用例在 `npx playwright test --workers=1 --reporter=list` 下全部 `ok`；命令在断言完成后因环境清理阻塞，未正常退出。
- 验证覆盖：schema v2、数量硬约束、别名归并、旧节点/旧关系不写入、Method paper_count 排除当前论文、IMPROVES_ON 集合约束、无图谱推荐降级、Qdrant abstract 保留、前端构建和 E2E 断言。
