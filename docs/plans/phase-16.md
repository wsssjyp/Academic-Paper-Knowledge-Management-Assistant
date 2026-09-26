# 阶段 16 规划 — v2 质量与检索优化

**日期**：2026-09-25
**状态**：规划中

## 1. 目标

在阶段 15 完成 v2 架构切换的基础上，提升系统可信度、长任务可靠性和可配置性。

主要目标：

- 把检索从论文级升级到 chunk 级，让 Agent 的回答能定位到原文片段。
- 把记忆、恢复、SSE 事件流补齐到可追踪、可恢复、可观测。
- 增加外部论文检索、分角色模型配置和真实基础设施集成验证。

## 2. 当前基线

- 后端入口为 `backend/app/v2/main.py`，运行依赖 Postgres、Redis、Qdrant、LangGraph。
- 当前向量索引只使用论文标题和摘要。
- LangGraph Run 有 Postgres checkpoint 和 append-only Event，但缺少启动时孤儿任务对账。
- 记忆有全局画像、thread 画像和 summary，但 summary 仍是最近消息拼接截断。
- 前端为 Next.js `web/`，已覆盖论文、图谱、建议、Agent 和画像页面。
- v1 SQLite/Neo4j/旧 Vite 已删除。

## 3. 阶段划分

### Phase 16-A：Chunk 级证据与检索

**实施状态**：代码已实施，定向测试通过；等待 Docker/Postgres/Qdrant 集成验收

**目标**

让每个论文原文块成为独立证据，检索、读取、引用和清理都基于 chunk。

**关键变更**

- Postgres 新增 `chunks` 表，字段包含：

```text
id
paper_id
chunk_index
content
page_start
page_end
section
previous_chunk_id
next_chunk_id
metadata
```

- 新增 Alembic migration `0002_chunks.py`。
- `V2VectorStore` 从每篇论文一个 point 改为每个 chunk 一个 point。
- Qdrant payload 保存 `paper_id`、`chunk_id`、页码、章节和原文。
- BM25 从论文级文档统计改为 chunk 级文档统计。
- `ingestion.py` 在解析后同时持久化 chunk。
- Agent 工具新增 `search_chunks`、`read_chunk`、`get_chunk_context`。
- `paper_read` 返回原文 chunk 而不是只返回摘要。
- `runtime.py` 的 citation 校验绑定到真实 chunk evidence。
- 删除论文时同步清理 chunks、Qdrant points 和 BM25。

**测试**

- chunk 写入、去重、前后邻接关系。
- chunk 级 dense + sparse 检索。
- 多篇论文相同或相似 chunk 的召回。
- 删除论文后无 chunk 残留。
- Agent 引用不存在 chunk 时校验失败。

**验收标准**

- 检索结果能返回 chunk 原文、页码和章节。
- Agent 回答能从 evidence_id 追溯到 chunk。
- 删除论文不会产生可检索孤儿数据。

### Phase 16-B：记忆、恢复与可观测性

**实施状态**：代码已实施，定向测试通过；等待 Docker/Postgres/Redis 集成验收

**目标**

让长任务可恢复，让记忆进入推荐链路，让 SSE 事件结构化和可审计。

**关键变更**

- `MemoryService` 的 profile 字段增加来源、时间和证据引用。
- `SummarizationMiddleware` 改为 LLM 滚动摘要。
- 增加待确认画像建议，用户可应用或忽略。
- `RecommendationService` 在生成前加载画像和 summary，并在完成后更新画像。
- `RunManager` 每个关键节点保存 checkpoint，并把 checkpoint 写入 Event。
- Worker 启动时对账遗留 `queued/running` Run，标记 interrupted 并解除永久锁。
- 增加 Run retry，从最近 checkpoint 恢复。
- Event 增加稳定 `event_key`、`parent_id` 和状态，SSE 支持同一事件更新。
- 前端 Agent 工作台按父子事件树渲染，并展示 token 用量。

**测试**

- 服务重启后对账 running Run。
- checkpoint 恢复不重复执行已完成工具。
- LLM 摘要失败时使用保守摘要。
- 画像建议应用和忽略。
- SSE `after_seq` 与 `Last-Event-ID` 补拉。

**验收标准**

- 服务重启后不会留下永久 running 锁。
- Agent 审批、中断、resume 和 retry 可恢复。
- 推荐请求能读取并更新画像。
- 事件树能在前端稳定更新而不是重复生成卡片。

### Phase 16-C：模型配置、外部检索与工程打磨

**实施状态**：代码已实施，定向测试通过；真实 Docker/Playwright 验收待环境可用

**目标**

提升模型和检索的可配置性，完成真实环境验证。

**关键变更**

- 增加分角色模型配置：search、read、analyse、writing、default。
- 增加模型连通性测试和系统设置 API。
- 增加统一外部检索服务，接入 arXiv、OpenAlex、Semantic Scholar。
- 外部检索作为只读 Agent 工具，带并发限制、超时和错误降级。
- 将 chunk 大小、overlap、记忆参数和上下文预算暴露为配置。
- readiness 返回 Postgres、Redis、Qdrant 分项状态。
- 增加 Postgres、Redis、Qdrant、Run 恢复和 SSE 集成测试。
- 增加 Playwright E2E，覆盖上传、chunk 证据、审批、resume 和画像。
- 在 Docker daemon 可用后执行完整 Compose 验收。

**测试**

- 多来源检索去重和错误隔离。
- 模型档位回退逻辑。
- Qdrant collection 不存在时 readiness 正确降级。
- Compose 健康检查。
- Playwright 核心用户路径。

**验收标准**

- `/api/v2/health` 在依赖正常时返回 `ok`，异常时返回 `degraded`。
- 外部检索失败不阻塞本地检索。
- `docker compose up -d --build` 可启动完整系统。
- Playwright 核心 E2E 通过。

## 4. 跨阶段约束

- 每个子阶段使用 `phase/16-{a|b|c}-{short-description}` 分支。
- Commit message 使用英文，格式为 `feat/fix/refactor/test/docs: description`。
- 普通实现阶段不修改 AGENTS.md，只在子阶段完成或架构变化时更新。
- Review 最多 2 轮，仍有 P0/P1 时停止并报告。
- 每个子阶段完成前运行定向测试。
- 合并前完成相关测试，不允许绕过 Review 直接合并。

## 5. 不涉及内容

- 不重新引入 SQLite、Neo4j 或 ChromaDB。
- 不实现登录、RBAC 和多租户。
- 不实现 K8s 或跨机器分布式部署。
- 不在本阶段实现 Vision、代码执行沙箱或大规模向量集群。

## 6. 假设

- 当前机器 Docker daemon 不可用，真实 Compose 和基础设施集成测试延后到环境可用后执行。
- 共享的 `parser.py`、`tag_extractor.py`、`entity_canonicalization.py` 继续保留供 v2 使用。
- 现有 LangGraph 主图、Tool Governance、Approval、Receipt 和预算机制保持，不推倒重写。

## 7. 建议顺序

```text
Phase 16-A：Chunk 级证据
  ↓
Phase 16-B：记忆与恢复
  ↓
Phase 16-C：配置、外部检索与集成
```
