# 论文助手

AI/ML 论文知识管理助手：上传论文 PDF 后自动解析文本、提取结构化标签，写入 Neo4j 知识图谱和 Qdrant 混合索引。系统同时提供两条并行工作流：

- 实验建议工作台：通过上下文记忆、Query Rewrite、稠密向量 + BM25 混合检索和图谱上下文生成结构化实验建议。
- 自主 Agent 工作台：通过 Router、Planner、Tool Gateway、Validator 和版本化 Memory 执行有计划、可观测、可审批、可恢复的研究任务。

## 功能

- PDF 上传、文本解析、元数据与去重
- LLM 标签提取：研究方向、方法、数据集、创新点、实验结果
- Neo4j 紧凑知识图谱：论文、方向、方法及关系；数据集、创新点和结果保存在 Paper 属性中
- Qdrant 稠密向量 + BM25 稀疏向量混合检索，使用 RRF 融合排名
- 实验建议工作台：thread 会话、追问、失败重试、来源绑定和结构化建议报告
- 三层上下文记忆：最近消息、rolling summary、全局/thread 局部研究画像
- 我的研究：手动画像字段、待确认自动建议、应用与忽略
- 自主 Agent：任务 Run、Plan/Step/ToolCall 时间线、Evidence/Claim/Citation、Approval、Retry、Resume、Cancel
- Agent SSE：append-only 事件流、事件序号补拉、`Last-Event-ID` 恢复
- 前端界面：论文库、论文详情、知识图谱、实验建议工作台、Agent 工作台

## 技术栈

- 后端：FastAPI、Python 3.11+、PyMuPDF、Pydantic Settings
- 图谱：Neo4j Community 5.x（Bolt）
- 向量库：Qdrant 单节点，dense + sparse named vectors
- Embedding：阿里云百炼 `qwen3.7-text-embedding-flash`
- LLM：OpenAI 兼容聊天接口，默认 DeepSeek
- 会话存储：SQLite；推荐系统使用 `recommendations.db`，Agent 使用独立的 `agent.db`
- Agent API / 实时事件：FastAPI REST + SSE
- 前端：Vite、React 18、Tailwind CSS、React Flow、lucide-react
- 测试：pytest、FastAPI TestClient、Playwright

## 目录结构

```text
backend/                 FastAPI 后端
  app/
    agent/               Agent 状态机、Router、Planner、Validator、Memory、Gateway
    agent/tools/         工具定义、Registry 和 Evidence Extractor
    models/              Pydantic 数据模型
    prompts/             LLM prompt 模板
    repositories/        Agent SQLite Repository
    routers/             API 路由
    services/            PDF、标签、图谱、向量、BM25、建议、Worker 和 SSE 服务
  tests/                 后端测试
frontend/                React 前端
  src/components/        UI 组件与页面组件
  src/services/          API 客户端
  e2e/                   Playwright E2E
docs/
  plans/                 阶段规划
  phases/                阶段完成总结
AGENTS.md                项目与 Agent 实施规范
```

## 环境要求

- Python 3.11+
- Neo4j Community 5.x
- Node.js 18+
- 阿里云百炼 DashScope API Key
- Docker（用于运行 Qdrant）

## 后端启动

1. 创建配置：

```powershell
cd backend
Copy-Item .env.example .env
```

2. 配置 `.env`：

```text
EMBEDDING_API_KEY=sk-your-dashscope-key
EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
EMBEDDING_MODEL=qwen3.7-text-embedding-flash
# 可选；不设置时启动阶段动态探测向量维度
# EMBEDDING_DIM=1536
CHAT_API_KEY=sk-deepseek-...
CHAT_BASE_URL=https://api.deepseek.com
CHAT_MODEL=deepseek-v4-flash
QDRANT_URL=http://localhost:6333
QDRANT_COLLECTION=papers
# 可选；本地 Docker 无认证时留空
QDRANT_API_KEY=
BM25_INDEX_PATH=./data/bm25_index.json
NEO4J_URI=bolt://localhost:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=your-password
UPLOAD_DIR=./uploads
RECOMMENDATIONS_DB_PATH=./data/recommendations.db
AGENT_DB_PATH=./data/agent.db
AGENT_WORKER_CONCURRENCY=1
AGENT_WORKER_POLL_INTERVAL=0.05
AGENT_MAX_STEPS=8
AGENT_MAX_ITERATIONS=12
AGENT_MAX_TOOL_CALLS=20
AGENT_MAX_REPLANS=1
AGENT_MAX_TIME_MS=120000
AGENT_MAX_TOKENS=20000
AGENT_MAX_COST=1.0
AGENT_CONTEXT_CHAR_BUDGET=16000
```

`OPENAI_API_KEY` / `OPENAI_BASE_URL` 仍可作为 embedding 和 chat 的兼容回退，但显式的 `EMBEDDING_*` 与 `CHAT_*` 配置优先级更高。

3. 安装依赖：

```powershell
python -m pip install -e ".[dev]"
```

4. 启动 Qdrant：

```powershell
docker compose up -d qdrant
docker compose ps
```

5. 启动 Neo4j，并确认 Bolt 端口 `7687` 可访问。

6. 启动后端：

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

后端启动时会初始化上传目录、推荐 SQLite、Agent SQLite、Agent Worker、Neo4j 约束和 Qdrant collection，并校验 BM25 统计与 Qdrant 文档数是否一致。Agent Worker 是进程内异步 Worker，不使用 FastAPI `BackgroundTasks` 作为可靠 Job 系统。

## 前端启动

```powershell
cd frontend
npm install
npm run dev
```

访问：`http://127.0.0.1:5173`

前端开发服务器通过 `/api` 代理到 `http://127.0.0.1:8000`。顶部导航包含 `论文库`、`Agent`、`实验建议` 和 `我的研究`。

## API 概览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查 |
| POST | `/api/papers/upload` | 上传 PDF，解析并写入 Neo4j、Qdrant dense + BM25 索引 |
| GET | `/api/papers` | 查询已入库论文 |
| GET | `/api/graph/subgraph/{paper_id}` | 查询论文 1-hop 子图 |
| POST | `/api/recommendations` | 根据研究问题生成实验建议 |
| GET/POST | `/api/recommendation-threads` | 查询或创建建议 thread |
| GET/PATCH/DELETE | `/api/recommendation-threads/{thread_id}` | 查询、重命名或删除 thread |
| POST | `/api/recommendation-threads/{thread_id}/messages` | 发起追问或原地重试失败消息 |
| PATCH | `/api/recommendation-threads/{thread_id}/profile` | 更新 thread 局部画像 |
| GET/PATCH | `/api/research-profile` | 查询或手动更新全局研究画像 |
| POST | `/api/research-profile/reset` | 重置全局研究画像 |
| GET | `/api/research-profile/suggestions` | 查询待确认画像建议 |
| POST | `/api/research-profile/suggestions/{id}/apply` | 应用画像建议 |
| POST | `/api/research-profile/suggestions/{id}/ignore` | 忽略画像建议 |
| GET/POST | `/api/agent/conversations` | 查询或创建 Agent 会话 |
| GET | `/api/agent/conversations/{conversation_id}` | 查询 Agent 会话和 Run |
| POST | `/api/agent/runs` | 创建并启动 Agent Run |
| GET | `/api/agent/runs/{run_id}` | 查询 Run、Plan、Step、ToolCall、Approval 和 Evidence |
| POST | `/api/agent/runs/{run_id}/resume` | 恢复 `WAITING_FOR_INPUT` 或 `PAUSED` Run |
| POST | `/api/agent/runs/{run_id}/retry` | 重试失败 Run，或重新入队等待输入的 Run |
| POST | `/api/agent/runs/{run_id}/cancel` | 取消 Run |
| POST | `/api/agent/runs/{run_id}/approvals/{approval_id}` | 批准或拒绝副作用工具 |
| GET | `/api/agent/runs/{run_id}/events` | SSE 事件流，支持 `after_seq` 和 `Last-Event-ID` |

推荐请求示例：

```json
{
  "query": "如何提升 Transformer 的推理效率？",
  "top_k": 5
}
```

Agent Run 请求示例：

```json
{
  "goal": "比较两种检索增强方法的实验差异",
  "mode": "plan_execute",
  "conversation_id": null
}
```

## 自主 Agent

Agent v1 与旧推荐系统数据隔离，使用独立的 Agent SQLite 表和进程内 Worker：

```text
POST /api/agent/runs
  -> Conversation / Turn / Job / Run
  -> Agent Worker
  -> Router
  -> Planner
  -> Tool Gateway
  -> ToolCall / Evidence / Event / Checkpoint
  -> Validator
  -> Memory Version
  -> AgentAnswer
```

当前注册的工具：

```text
paper_read
qdrant_hybrid_search
neo4j_subgraph_query
neo4j_research_context
list_papers
create_graph_relation   # 必须审批
```

Router 支持 `fixed`、`react`、`plan_execute` 和 `needs_clarification`。Router 失败时回退到只读 `fixed` 模式。Planner 只能生成 Registry 中已注册且参数通过 Pydantic Schema 校验的 Step。

Tool Gateway 负责：

```text
参数校验
Policy 工具范围交集
Approval 确认
action_id / idempotency_key 幂等
timeout / retry
进程内滑动窗口限流
ToolCall / Event / Checkpoint / Evidence 持久化
```

只读工具可以自动执行。`create_graph_relation` 会进入 `AWAITING_APPROVAL`，批准后才执行 Neo4j 写入。超时或无法确认的副作用调用会进入 `UNKNOWN`，Run 进入 `WAITING_FOR_INPUT`。

最终回答必须通过 Deterministic Validator 和 LLM Judge；Claim 和 Citation 必须指向已持久化 Evidence。Validator 通过后，Orchestrator 才会提交新的 Memory Version。

## Agent SSE

事件保存在 append-only `agent_events` 表。SSE 只负责传输实时更新，断线后可以通过 `after_seq` 或 `Last-Event-ID` 补拉：

```text
GET /api/agent/runs/{run_id}/events?after_seq=0
GET /api/agent/runs/{run_id}/events
Last-Event-ID: 12
```

前端收到 SSE 事件后刷新 REST 当前状态。主要事件包括：

```text
run.created
plan.created
step.started
tool_call.started
approval_required
tool_call.succeeded
tool_call.failed
tool_call.unknown
plan.replanned
run.waiting_approval
run.waiting_for_input
run.succeeded
run.failed
run.cancelled
```

## 混合检索

每篇论文以 `title + abstract` 作为检索文本，同时写入 Qdrant 的两个 named vectors：

```text
dense  : qwen3.7-text-embedding-flash 生成的稠密向量
sparse : BM25 权重生成的稀疏向量
```

查询时两路独立检索，分别取候选集后使用 RRF（Reciprocal Rank Fusion）融合排名。任一路失败时会自动降级到另一路，只有两路都失败或都为空时才返回 404。BM25 的全局文档频率和 `chunk_id → unique_tokens` 映射持久化在 `BM25_INDEX_PATH`，启动时会校验 Qdrant 文档数量并在必要时自动重建。

## 索引迁移与重建

阶段 7 之后项目不再使用 ChromaDB，旧 `chroma_data/` 中的向量不会自动迁移到 Qdrant。升级后需要按以下顺序重建索引：

1. 启动 Qdrant：`docker compose up -d qdrant`
2. 配置 `EMBEDDING_*` 和 `QDRANT_*` 环境变量
3. 重新上传已有论文，让系统重新执行 embedding、BM25 统计和 Qdrant 写入
4. 确认 `backend/data/bm25_index.json` 已生成，且后端日志中没有文档数校验失败

如果只删除 Qdrant collection 但保留 `bm25_index.json`，启动时会根据文档数不一致自动重建 BM25 统计；如果两边的数据都清空，则需要重新上传论文。确认不再回滚到旧版本后，可以手动删除 `backend/chroma_data/` 释放磁盘空间。

## 知识图谱 Schema

节点：

```text
Paper Direction Method
```

主要关系：

```text
Paper -[:BELONGS_TO]-> Direction
Paper -[:PROPOSES]-> Method
Paper -[:COMPARES_WITH]-> Method
Method -[:IMPROVES_ON]-> Method
```

`Dataset`、`Innovation`、`Result` 不再创建节点。相关信息保存在 Paper 的 `raw_keywords`、`directions`、`proposed_methods`、`compared_methods`、`innovations`、`datasets`、`result_summaries` 和 `method_improvements` 属性中。推荐接口在 Neo4j 缺少图谱上下文时会使用 Qdrant 的 title 和 abstract 降级生成建议。

## 会话与记忆

推荐工作台使用 `recommendations.db` 持久化 thread、消息、rolling summary、全局研究画像和待确认画像建议。生成追问时加载最近 6 轮消息、thread summary 和研究画像，先执行 Query Rewrite，再复用 Qdrant + Neo4j 检索上下文。每 4 轮尝试更新一次 rolling summary；摘要失败不会阻断主报告。

上一轮来源只影响 Query Rewrite，不会作为本轮实验证据。主报告中的 `related_papers` 会在后端按本轮来源做代码级校验并裁剪。

Agent 工作台使用 `agent.db` 持久化 Conversation、Turn、Job、Run、Plan、Step、ToolCall、Approval、Checkpoint、Event、Evidence 和 Memory Version。`profile.*` 记忆变更保留为 Agent 专属 pending suggestion，不直接覆盖旧研究画像。

## 测试

后端：

```powershell
cd backend
python -m pytest tests -q -p no:langsmith -p no:cacheprovider --disable-warnings
```

真实 Qdrant 集成测试默认跳过，设置 `RUN_QDRANT_INTEGRATION=1` 并启动 Qdrant 后启用：

```powershell
$env:RUN_QDRANT_INTEGRATION="1"
python -m pytest tests/test_qdrant_integration.py -q
```

真实 embedding API 可用性测试默认跳过，配置好 `EMBEDDING_API_KEY` 后启用：

```powershell
$env:RUN_EMBEDDING_API_TEST="1"
python -m pytest tests/test_embedding_api.py -q
```

前端构建：

```powershell
cd frontend
npm run build
```

前端 E2E（使用系统 Microsoft Edge）：

```powershell
cd frontend
npm run test:e2e
```

Agent 定向测试：

```powershell
cd backend
python -m pytest tests/test_agent_api.py tests/test_agent_sse.py tests/test_agent_orchestrator.py -q -p no:langsmith -p no:cacheprovider --disable-warnings
```

## 项目状态

阶段 1 至阶段 13 已完成：

1. 后端骨架 + PDF 解析
2. 标签提取
3. 知识图谱 + 向量存储
4. 实验建议 Agent
5. 前端界面
6. 测试 + 打磨
7. Qdrant 混合检索升级
8. 知识图谱 v2
9. 实验建议工作台与上下文记忆
10. 自主 Agent 状态与持久化底座
11. Tool Registry、Policy 与 Gateway
12. Orchestrator、LLM Roles 与 Memory
13. Agent API、SSE 与前端工作台

更详细的阶段记录见 `docs/phases/`。项目实施规范与多 Agent 工作约定见 `AGENTS.md`。

## Agent v1 已知限制

- 生产化前需要在真实 LLM、Neo4j 和 Qdrant 服务上执行完整 Agent 集成测试。
- Approval 通过后的长耗时副作用工具仍在审批 HTTP 请求内执行，后续建议迁移到 Worker 任务。
- SSE 尚未提供心跳事件和连接级限流。
- 当前为单用户本地应用，不包含登录、RBAC 和多租户隔离。
- Planner 和 Answer 使用结构化 JSON 决策，尚未切换为 OpenAI 原生 Function Calling。
