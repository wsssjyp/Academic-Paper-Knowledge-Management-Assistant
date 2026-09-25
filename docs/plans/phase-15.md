# 阶段 15 规划 — 论文助手 v2 架构升级

**日期**：2026-09-20
**Planner**：Codex（主 agent）
**状态**：已完成（v2 已切换为唯一运行路径，真实 Docker 集成验收待环境可用）

## 前置条件

- 阶段 1 至阶段 14 已完成。
- 当前为单用户本地应用，后端 FastAPI + SQLite/Neo4j/Qdrant，前端 Vite + React。
- 本轮升级目标为单机自托管团队版，第一阶段不实现登录、RBAC、多租户和 K8s。

## 本阶段目标

将当前单体本地应用升级为新的分层架构：

```text
Experience/Client    Next.js
API/Gateway          Nginx + FastAPI
Agent Runtime        LangGraph + LangChain + RunManager + State
Middleware/Context   Summarization / Memory / Todo / Upload
Capability           Tools + Skills + MCP + Subagents
Execution            Sandbox 接口（第一阶段 disabled）
Persistence          Postgres + Redis + Qdrant + Filesystem
```

核心取舍：

- Agent Runtime 一次性重写为 LangGraph/LangChain。
- 全量 v2 API，不保留旧接口兼容层。
- 彻底移除 SQLite 和 Neo4j。
- 保留 Qdrant dense + sparse 混合检索。
- Neo4j 图数据一次性导出到 Postgres 关系表。
- SQLite 旧数据不迁移。
- 前端迁移到 Next.js 并同步重设计。

## 架构决策

### Client / Gateway

- Next.js 使用 standalone Node server，位于 Nginx 后。
- Next.js 第一阶段只做客户端壳，浏览器直连 FastAPI。
- Nginx：`/` 反代 Next.js，`/api/v2` 反代 FastAPI。
- SSE 关闭 buffering，上传由 FastAPI 处理并设置 body 限制。

### Agent Runtime

- 使用官方 `langgraph-checkpoint-postgres` 和 `langgraph-store-postgres`。
- 主图固定为 `context → agent → validate → finalize`。
- `agent` 内含单 ReAct Function Calling 循环。
- RunManager 只做薄生命周期门面。
- 审批与澄清使用 LangGraph `interrupt()`，通过 `Command(resume=...)` 恢复。
- State 使用 namespaced TypedDict：

```text
messages
thread_data
todo
memory
receipts
control
final_answer
```

- 工具执行结果以 receipt 附着在 `ToolMessage` 上，由 checkpoint 持久化。

### Middleware / Context

- 自定义 `AgentMiddleware` hooks。
- `before_* / after_*` 编译为 LangGraph 节点。
- `wrap_*` 组成节点内 handler chain。
- 第一阶段实现 ThreadData、Uploads、Summarization、Memory、Todo、Clarification。
- Memory 使用 `global/user/thread` 三个 namespace 写入 LangGraph Store。
- Todo 是 Run 级 checkpoint state。
- Vision 不保留。
- Sandbox 只定义 `ExecutionEnvironment` 协议和 disabled 实现。

### Capability / Governance

- 统一 ToolSpec/Skill 注册表。
- 内部工具、MCP adapter、Subagent 都生成 LangChain Tool。
- MCP 只允许外部只读 Server，配置 allowlist，带超时并在不可用时降级。
- Subagent 通过 `delegate_subagent` 工具创建一次性 child graph。
- SubagentExecutor 管理 child graph 生命周期。
- Governance 统一执行 Policy、Approval、幂等、超时、限流、RunBudget、错误分类重试和循环签名检测。
- 读工具自动执行，写工具统一审批。
- 最终回答为 `FinalAnswer { summary, claims[], citations[] }`。
- citation 必须指向持久化 Evidence ID。

### Persistence / Infrastructure

- Postgres 使用 `app` 与 `langgraph` 两个 schema。
- Postgres 承载应用数据、LangGraph Checkpoint/Store 和 BM25 状态。
- Redis 负责实时流、分布式协调、缓存和 Redis Streams。
- Qdrant 继续负责 dense + sparse 混合检索。
- Paper、Direction、Method 与关系改为 Postgres 关系表。
- 上传文件放在 Docker 命名卷，元数据写入 Postgres。
- SQLite 彻底移除。
- Neo4j 下线，已有图数据一次性导出到 Postgres。

## Phase 划分

| Phase | 内容 | 依赖 |
|---|---|---|
| 1 | 基础设施、依赖与 Compose | 无 |
| 2 | Postgres 持久化与 Neo4j 数据导出 | Phase 1 |
| 3 | 领域服务与异步论文摄取 | Phase 2 |
| 4 | LangGraph Agent Runtime | Phase 2、3 |
| 5 | Governance 与 Capability | Phase 4 |
| 6 | Middleware、Memory 与 API v2 | Phase 4、5 |
| 7 | Next.js 前端重设计、E2E 与切换 | Phase 6 |

### Phase 1：基础设施、依赖与 Compose

目标：建立可运行的新技术栈骨架，旧代码暂不删除。

- 后端新增 `sqlalchemy[asyncio]`、`asyncpg`、`alembic`、`redis`、`langgraph`、`langchain`、`langgraph-checkpoint-postgres`、`langgraph-store-postgres`。
- 移除 `neo4j`，保留 `qdrant-client`、`PyMuPDF`。
- `config.py` 移除 SQLite、Neo4j、Chroma 配置。
- 新增 `POSTGRES_URL`、`REDIS_URL`、`LANGGRAPH_*`、`MCP_*`、`OTEL_*`。
- 扩展 `docker-compose.yml`：Nginx、Next.js、FastAPI、Postgres、Redis、Qdrant。
- 新建 Next.js standalone 镜像、FastAPI 镜像、Nginx 配置。
- 提供 `/api/v2/health`。

验收：

- `docker compose up -d` 后各服务健康检查通过。
- FastAPI `/api/v2/health` 可访问。

### Phase 2：Postgres 持久化与 Neo4j 数据导出

目标：建立 Postgres 作为唯一 Durable State Store，并把已有图数据迁入关系表。

- Alembic 建立 `app` 与 `langgraph` 两个 schema。
- `app` 表：`users`、`threads`、`messages`、`runs`、`events`、`papers`、`directions`、`methods`、`paper_relations`、`uploads`、`bm25_state`。
- 创建固定 `default_user`。
- 引入 LangGraph 官方 Postgres Checkpointer/Store migration。
- 编写 `neo4j_export_to_postgres.py`。
- 导出 `Paper/Direction/Method` 与 `BELONGS_TO/PROPOSES/COMPARES_WITH/IMPROVES_ON`。
- 不迁移 SQLite。

验收：

- 空库 migration 成功。
- 导出脚本在样本 Neo4j 数据上无损生成 Postgres 关系记录。

### Phase 3：领域服务与异步论文摄取

目标：把 PDF 解析、标签提取、检索和图查询迁移到 Postgres/Qdrant，去 Neo4j。

- 改造 `parser.py`、`tag_extractor.py`、`graph_store.py`。
- Paper 主数据和关系写 Postgres。
- 保留 Qdrant dense + sparse 混合检索。
- BM25 统计从 JSON 文件迁移到 Postgres。
- 新增 `ingestion_worker`，消费 Redis Stream `paper_ingestion`。
- `POST /api/v2/papers/upload` 返回 `202 + paper_id`。
- 摄取进度写入统一 EventSink。
- 领域工具改为 `postgres_graph_query`、`paper_relation_create`。

验收：

- 上传 PDF 后异步完成入库。
- 混合检索和 1-hop/多跳关系查询测试通过。

### Phase 4：LangGraph Agent Runtime

目标：一次性替换现有 Orchestrator/Worker，建立单 ReAct LangGraph Runtime。

- 定义 namespaced State。
- 实现四节点主图：`context → agent → validate → finalize`。
- `agent` 内含 LangChain Function Calling 循环。
- 实现薄 RunManager。
- 接入官方 Postgres Checkpointer/Store。
- 审批与澄清使用 `interrupt()` 和 `Command(resume=...)`。
- 实现统一 EventSink。
- SSE 支持 `after_seq`、`Last-Event-ID`。
- LLM/Embedding 改走 LangChain 抽象。

验收：

- mocked LLM 下 ReAct 循环、interrupt、receipt、恢复和事件补拉测试通过。

### Phase 5：Governance 与 Capability

目标：实现统一工具治理、技能打包、MCP 和 Subagent。

- 建立 ToolSpec/Skill 统一注册表。
- 实现 Governance。
- 实现 receipt 模型并附着 `ToolMessage`。
- 保留 Evidence 与 FinalAnswer citation 校验。
- 实现 MCP Client。
- 实现 `delegate_subagent` 工具和 SubagentExecutor。
- 主 Agent 对子结果做确定性 + LLM 双检。

验收：

- 工具审批、预算超限、错误重试、循环停止、MCP 降级、子 Agent 验证测试通过。

### Phase 6：Middleware、Memory 与 API v2

目标：完成 Agent 中间件、三级记忆和 Thread 核心 v2 API。

- 实现自定义 `AgentMiddleware` hooks。
- 实现 ThreadData、Uploads、Summarization、Memory、Todo、Clarification。
- Memory 写入 LangGraph Store。
- Todo 写 checkpoint state。
- 定义 `ExecutionEnvironment` 协议与 disabled 实现。
- 完成 v2 Thread/Run/Message/Event API。
- Run 默认异步 `202`，支持 `sync=true`。
- Redis Stream `agent_run` 触发 Worker。

验收：

- 后端全链路集成测试通过。
- 推荐工作流使用 Qdrant + Postgres 关系图 + 三级 Memory。

### Phase 7：Next.js 前端重设计、E2E 与切换

目标：完成前端 Next.js 重设计和整体切换。

- 迁移并重设计论文库、论文详情、知识图谱、推荐工作台、Agent 工作台。
- 实现 v2 API 客户端与 SSE 客户端。
- Playwright E2E 覆盖上传、检索、推荐、Agent Run、审批、resume 和 SSE。
- 删除旧 Vite 前端和旧 Agent Runtime。
- 更新 README、`.env.example`、AGENTS.md 阶段记录和部署文档。

验收：

- `npm run build` 与 Playwright E2E 通过。
- 最终 Compose 一键启动完整 v2 系统。

## 跨阶段约束

- 每个 Phase 使用 `phase/15-{n}-{short-description}` 分支。
- Commit 使用 `feat/fix/refactor/test/docs` 格式，description 使用英文。
- Phase 结束前完成定向测试并更新 `docs/phases/phase-15.md`。
- Review 最多进行 2 轮，仍有 P0/P1 时停止并报告。
- 普通实现阶段不修改 AGENTS.md，仅在 Phase 7 整体完成后更新阶段记录。

## 验证标准

- 新系统可在单台机器通过 Compose 启动。
- PDF 上传异步摄取完成。
- 混合检索返回稳定结果。
- Agent 可完成 ReAct 循环、审批、澄清、恢复和子任务委派。
- SSE 可实时传输并支持断线补拉。
- 旧 SQLite/Neo4j 服务下线后，新系统不再依赖二者。

## 不涉及内容

- 不实现登录、RBAC 和多租户。
- 不实现 K8s。
- 不实现 Vision。
- 不引入 Docker/E2B/BoxLite 沙箱执行。
- 不迁移 SQLite 旧数据。
- 不保留旧 `/api/agent` 兼容层。
