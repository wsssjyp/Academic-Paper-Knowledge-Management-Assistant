# Phase 15 实施记录 —— 论文助手 v2 架构升级

**日期**：2026-09-21  
**状态**：已完成（代码与本地可执行验证），真实 Docker 集成验收因本机 daemon 不可用保留待测

## 已完成内容

### 基础设施与持久化

- 新增 `backend/app/v2/`，与 legacy 入口隔离，默认 v2 入口为
  `app.v2.main:app`。
- 新增 Postgres SQLAlchemy 模型、Alembic 迁移、`app`/`langgraph` schema。
- 新增 Redis Streams 封装，支持论文摄取流和 Agent Run 流。
- 扩展 `docker-compose.yml`，包含 Nginx、Next.js、FastAPI、Postgres、
  Redis、Qdrant 和持久化卷。
- 新增 `backend/Dockerfile`、`web/Dockerfile`、`deploy/nginx.conf`。

### 领域与运行时

- 新增 Postgres 论文、上传、关系、事件、会话和运行 Repository。
- 新增 Postgres-backed BM25 状态与 Qdrant dense + sparse 混合检索。
- 新增异步论文摄取服务和 Redis Worker。
- 新增 LangGraph `context -> agent -> validate -> finalize` 主图、
  Native Function Calling ReAct 循环、审批中断和 `Command(resume=...)`。
- 新增 append-only EventSink、RunManager、Receipt、Evidence 和
  FinalAnswer citation 校验。
- 新增 ToolRegistry、Tool Governance、预算、重试、幂等和循环检测。
- 新增 MCP allowlist adapter 与 one-shot Subagent 委派。
- 新增 LangGraph Postgres Checkpointer/Store 生命周期和内存降级。
- 新增 ThreadData、Uploads、Memory、Summarization、Todo、Clarification
  middleware 与 disabled ExecutionEnvironment。
- 新增 v2 Thread/Run/Event/SSE、Papers、Recommendations、Profile API。

### 前端

- 新增 Next.js standalone 工作台 `web/`。
- 页面覆盖总览、论文库、论文详情、知识图谱、实验建议、Agent 工作台和
  研究画像。
- API 客户端统一指向 `/api/v2`。

## 修改文件

主要新增和修改：

- `backend/app/v2/**`
- `backend/alembic/**`
- `backend/alembic.ini`
- `backend/scripts/neo4j_export_to_postgres.py`
- `backend/Dockerfile`
- `backend/pyproject.toml`
- `web/**`
- `deploy/nginx.conf`
- `docker-compose.yml`
- `backend/.env.example`
- `README.md`
- `AGENTS.md`

## 验证结果

- `pytest -q`：v2 保留测试集 33 passed。
- `npm run build`（web）：Next.js 生产构建通过。
- `alembic upgrade head --sql`：成功生成 v2 初始迁移 SQL。
- `docker compose config --quiet`：Compose 配置语法通过。

## 与原计划的偏差

1. Docker daemon 在当前环境不可用，仅安装了 Docker CLI。因此未能执行
   `docker compose up -d`、真实 Postgres/Redis/Qdrant 集成测试和 Playwright
   E2E。
2. 已删除 legacy SQLite/Neo4j 代码、旧 Vite 前端、旧 Agent Runtime 和旧
   测试；`neo4j` 依赖已从 `pyproject.toml` 移除。共享的 PDF 解析、标签提取、
   实体规范化和 Paper/Recommendation 模型保留供 v2 复用。
3. LangGraph 审批中断采用持久化 pending tool call 与独立 approval 节点，
   以保证恢复后不会重复调用模型；这比单节点内直接中断更符合可恢复要求。

## 遗留问题

- 需要可用 Docker daemon 后执行完整 Compose 验收：
  `docker compose up -d --build`，检查 `/api/v2/health`。
- 需要运行真实 Postgres、Redis、Qdrant 集成测试。
- 需要运行 `web` Playwright E2E。
- 验收通过后再删除 legacy SQLite/Neo4j runtime、旧 Vite 前端和相关依赖。

## 就绪状态

v2 代码、迁移、运行时和前端已完成，剩余工作仅真实 Docker 基础设施验收。
