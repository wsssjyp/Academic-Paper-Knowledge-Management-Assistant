# 阶段 4 完成总结 — 实验建议 Agent

**完成日期**：2026-09-08

## 目标实现情况

阶段 4 已实现实验建议生成管道：

1. 用户向 `POST /api/recommendations` 提交研究问题和 `top_k`。
2. `VectorStore.semantic_search()` 先做语义检索。
3. `GraphStore.get_research_context()` 获取论文直接关系和二跳关系，包括 `Result -[:ON_DATASET]-> Dataset`、`Method -[:IMPROVES_ON]-> Method` 等上下文。
4. `RecommendationAgent.generate_recommendations()` 将检索结果和图谱上下文交给 OpenAI，要求输出中文结构化实验建议。
5. API 返回 `query`、`sources` 和 `report`，其中报告包含 `summary / experiments / risks / next_steps`。

失败行为已定义：没有语义结果或图谱上下文时返回 404；LLM 调用失败或 JSON 结构非法时返回 502。

## 实际修改文件

| 文件 | 说明 |
|---|---|
| `backend/app/models/recommendation.py` | 请求、来源、建议和报告模型 |
| `backend/app/prompts/recommendation.py` | 中文结构化建议 prompt |
| `backend/app/services/recommendation_agent.py` | OpenAI 调用与响应校验 |
| `backend/app/services/graph_store.py` | 1-hop 与 2-hop 研究上下文查询 |
| `backend/app/routers/recommendations.py` | `POST /api/recommendations` |
| `backend/app/main.py` | 注册推荐路由 |
| `backend/.gitignore` | 忽略日志文件 |
| `backend/tests/*` | 图谱序列化、建议生成、推荐 API 测试 |

## 验证结果

已运行：

```text
python -m pytest tests -q -p no:langsmith -p no:cacheprovider --disable-warnings
```

结果：`23 passed, 0 failed, 0 errors, 3 warnings`。覆盖内容：

- 1-hop 与 2-hop 图谱上下文序列化。
- 未知论文返回空上下文。
- 推荐 prompt 包含用户问题、图谱上下文和 JSON schema。
- OpenAI 返回值的 Pydantic 校验。
- `.POST /api/recommendations` 端到端流程。
- 无相关论文时的 404 行为。

导入检查通过：`app.main`、`graph_store`、`recommendation_agent` 均可导入。

## 与计划的偏差

- 本阶段没有预先生成 `docs/plans/phase-4.md`，实现依据 AGENTS.md 的核心业务流程直接执行。
- `top_k` 默认 5、上限 20；未实现 token 预算裁剪，后续如果论文图谱非常大再优化。

## 遗留问题

| 级别 | 描述 |
|---|---|
| P2 | 本机 Neo4j 未启动，未做真实数据库联调 |
| P2 | OpenAI 调用在测试中使用 fake client，未产生真实 API 消耗 |
| P3 | 建议报告尚未持久化，仅即时返回 |

## 下一阶段就绪状态

阶段 5（前端界面）可以开始。后端已具备上传、子图查询和建议查询 API，前端可实现上传、图谱可视化和建议报告三个核心视图。
