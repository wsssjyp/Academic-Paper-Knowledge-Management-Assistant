# 论文助手

面向 AI/ML 研究的论文知识管理与写作助手。上传 PDF 后，系统异步解析论文、提取结构化标签，写入 PostgreSQL 关系图谱和 Qdrant 混合索引；用户在固定项目的研究对话中检索证据、讨论实验、管理研究记忆，并在多文件写作工作台中审阅和接受论文修改。

> 状态更新：2026-10-31。阶段 1–17 已完成，阶段 18–26 仍在进行中。后续功能已有实现及定向验证，部分取得隔离真实服务证据，但完整应用、沙箱恢复和专业任务最终交付仍有待验收项。代码实现、离线回归和真实环境验收分别记录，不据单项通过登记阶段完成。

## 功能与使用入口

| 入口 | 当前能力 |
| --- | --- |
| `/` | 研究总览、工作流入口与服务状态 |
| `/library` | PDF 上传、去重、异步摄取、论文列表、详情和证据切片 |
| `/graph` | 论文、研究方向、方法及其关系浏览 |
| `/chat` | 固定项目的研究对话、流式回答、实验卡片、引用、审批、信息补充及任务时间线 |
| `/draft` | 多文件代码/PDF 工作台、不可变草稿修订、候选三方合并、正式版本接受与恢复、项目工作笔记 |
| `/profile` | 研究画像及偏好管理 |
| `/settings` | 应用设置 |

原 `/agent`、`/recommendations` 页面均跳转至 `/chat`。旧实验建议 `POST /api/v2/recommendations` 返回 410，统一使用 thread/Run API。新会话必须绑定项目，支持页内创建项目、重命名、归档和恢复；归档后的删除为逻辑删除，保留底层审计和 Checkpoint。

- **论文检索**：MinerU Markdown 解析、章节语义切片和主题前缀；方向、方法、数据集、创新点及结果标签；Qdrant dense + BM25 sparse 检索与 RRF 融合；PostgreSQL 关系查询。
- **Agent 运行**：LangGraph、Function Calling、持久 Run 队列、Checkpoint 恢复、取消、审批与 SSE 事件补拉。图、Middleware 顺序与 Run 转移规则集中定义，状态变更使用事务入口。
- **专业协作**：主 Agent 规划、调度、审核和整合；资料、写作、实验角色按需启动，最多两个持久子任务并行。交接须经主 Agent 审核，每任务最多两轮返工；子任务只写独立输出，正式正文由用户接受。
- **写作与资料**：项目材料、固定修订草稿只读引用、用户技能不可变版本、项目指令发布、共享文件，以及可选 OpenSandbox 执行。执行授权和正文接受分别确认。
- **记忆与上下文**：保留章节工作笔记、自由笔记及修订；新增结构化长期记忆、相关性召回、来源追踪、更正/确认/遗忘治理，以及可选的上下文预算、历史回读、临时支线和手动整理。
- **可靠性与权限**：Cookie 会话认证、多用户资源归属检查、写工具持久幂等和审批绑定、参数修正与有界重试、未知写结果核对、可选 Redis 限流/熔断及 Checkpoint 读取缓存。

上述新增能力的默认开关和验收限制见下文；功能已实现不代表默认启用。

## 技术栈与架构

| 层 | 实现 |
| --- | --- |
| 前端 | Next.js 15、React 19、TypeScript、Tailwind CSS、CodeMirror、react-markdown / KaTeX |
| 后端 | FastAPI、Python 3.11+、SQLAlchemy async、Alembic |
| Agent | LangGraph、LangChain、DeepAgents 只读历史 facade、OpenAI 兼容聊天接口 |
| 数据 | PostgreSQL 16（业务表、Checkpoint、Store）、Redis、Qdrant dense / BM25 sparse |
| 异步投递 | PostgreSQL 事务投递表 + RabbitMQ 4.4 |
| 模型 | 独立 `CHAT_*` / `EMBEDDING_*` 配置；示例采用 DeepSeek 和百炼 `qwen3.7-text-embedding-flash` |
| PDF | 论文正文使用 MinerU；PyMuPDF 用于 PDF 校验及兼容解析，Ghostscript 用于预处理 |
| 工具与执行 | 独立内部 MCP Server，可选 OpenSandbox 1.1.1 |
| 验证 | pytest、FastAPI TestClient、Playwright |

```text
论文 PDF
  → 校验、原件 SHA-256 去重、持久化上传与投递记录 → RabbitMQ
  → Ghostscript 预处理 / 连续页拆分 → MinerU Markdown 与图像资产
  → 章节语义切片、主题前缀、标签提取
  → PostgreSQL 论文/关系/切片 + Qdrant dense / sparse 索引

项目研究对话
  → 持久 Run 队列 → Checkpoint / 项目笔记 / 受治理记忆
  → 上下文准备 → 可选意图识别 → 主 Agent 规划
  → 内部 MCP 检索/回读、专业任务委派、授权工作区任务
  → 主审核、证据与权限校验 → 回答 / 实验建议 / 待接受候选
  → SSE 与持久事件、独立结果交付、后台记忆更新
```

论文库为共享资源；项目、会话、记忆、工作区和产物按用户及项目校验权限。当前内部 MCP **contract 4** 提供 11 个业务工具，包括论文检索/回读、外部论文搜索、关系查询/写入、项目材料和固定修订草稿读取。外部检索默认关闭，必须同时满足 Run 固定选项和服务端权限；资料角色仅使用内部论文库及项目材料。信息补充、历史上下文与子任务调度由 Runtime 本地控制。MCP 握手或契约校验失败时不回退到本地业务实现。

### RabbitMQ 消息队列

论文解析、入库和异步 Agent Run 统一由 RabbitMQ 投递。**PostgreSQL 仍是任务状态、会话顺序和重试计划的事实源**。上传或异步 Run 请求在同一事务中写入业务记录和待投递记录，提交后即可返回已受理。后台再发布持久消息并等待 broker 的发布确认；发布失败或超时由投递表安排补发。普通消息只包含 `v`、`kind`、`dispatch_id`：原 PDF 和入库快照保存在上传卷，Run 输入与 Checkpoint 保存在 PostgreSQL，worker 根据 ID 读取。

主交换机 `paper.tasks.v2` 使用 `topic`，按 `<任务类型>.<优先级>` 精确绑定。每条工作队列有固定优先级、并发、恢复规则和死信目标。

| Routing key | 工作队列 | 每进程并发 / Prefetch | 死信队列 |
| --- | --- | ---: | --- |
| `paper.parse.normal` | `paper.parse.normal.queue` | 2 | `paper.parse.dead.queue` |
| `paper.ingest.normal` | `paper.ingest.normal.queue` | 1 | `paper.ingest.dead.queue` |
| `agent.run.normal` | `agent.run.normal.queue` | 6 | `agent.run.dead.queue` |
| `agent.compile.normal` | `agent.compile.normal.queue` | 1 | `agent.compile.dead.queue` |
| `agent.context.low` | `agent.context.low.queue` | 1 | `agent.shared.dead.queue` |

- **兜底和死信**：`agent.default.queue` 的 `#` 只绑定备用交换机 `paper.tasks.v2.unrouted`。未匹配的有效投递在 PostgreSQL 标为 `routing_blocked` 并告警，兜底消费者不执行任务。非法工作消息和达到 broker 重投上限的消息走 `paper.tasks.v2.dead`；重试耗尽或需核对的异常终态另有持久化诊断，死信不自动重放。
- **ACK 与恢复**：论文入库在完成、安排下次重试或写入失败终态后才 ACK，按已保存的阶段续跑。Agent Run 在取得执行权并消耗投递记录的事务提交后 ACK，执行恢复由 Run 状态机和 Checkpoint 接管。重复投递经数据库检查后跳过；结果未知的编译或沙箱写操作不会自动重放。Run 提前 ACK 后仍由信号量限制实际执行并发。
- **投递职责**：独立 `paper-worker` 仅扫描 `paper_parse/paper` 及对应诊断；后端仅扫描 `run` 及对应诊断。Compose 用同一份队列环境配置，论文进程不会认领或推迟 Run 投递。
- **部署与切换**：Compose 包含 RabbitMQ，旧 [Compose 覆盖文件](compose.rabbitmq.yml) 保留为空兼容入口。任务传输固定为 RabbitMQ，已移除 Redis Streams 实现及传输开关。已有环境需升级到 0022_parser_pipeline，在停止旧生产者和消费者的维护窗口中，从 PostgreSQL 恢复待投递任务；旧版本回滚需独立部署流程。Redis 继续承担 SSE 唤醒、缓存、网关和 MinerU 限流。详见 [切换与验收手册](docs/testing/rabbitmq-cutover.md)。
- **监控**：readiness 的 `dependencies.rabbitmq/task_queue` 保持字符串状态，顶层 `task_queue` 包含 broker/队列状态、消费者数量、死信和未路由积压，以及 Outbox 最老待投递时间、发布失败和路由隔离数。探针只做被动检查，不创建队列。Worker 每 30 秒输出 `task_queue_snapshot`；死信诊断和排队年龄单独告警，不因已失败任务、会话排序或延迟重试阻断正常服务。

### SSE 事件与页面恢复

Run 由后台独立执行，页面刷新、切换会话或 SSE 断开不会取消任务。当前设计分三层：

| 层 | 实现 |
| --- | --- |
| 页面恢复 | 进入或刷新会话时，前端并行读取 `/threads/{id}/messages?latest=true` 和 `/threads/{id}/state`。正式消息从 LangGraph Checkpoint 恢复，状态接口提供活动 Run、队列与待交付结果。目前没有与事件序号绑定的服务端展示快照；未完成的回答通过回放重建。 |
| Event Log | PostgreSQL 按 Run 持久化有序事件。只有事务提交后才唤醒订阅；Redis Pub/Sub 仅传递唤醒提示，各 API 进程共享订阅，事件内容和游标仍以 PostgreSQL 为准。 |
| Live Stream | `/runs/{id}/events/stream` 校验用户和 Run 归属后释放鉴权连接，再按 `after_seq` / `Last-Event-ID` 分批补读。Redis 正常时每 12–15 秒兜底查库，检测到断开时使用约 0.5–4 秒的退避轮询。Run 进入终态且剩余事件发完后，发送 `run.terminal` 并关闭流；成功完成的 Run 还需等到结果交付。 |

前端在 SSE 正常时暂停重复的 HTTP 轮询，断线时恢复轮询。同页重连保留已渲染内容并从游标续读；切换会话清空展示事件时也清空游标，切回后回放已有事件，再接收新输出。

| 修复与对照场景 | 修复前 | 修复后 |
| --- | --- | --- |
| 鉴权连接释放：15 条空闲 SSE | 14 条建立，第 15 条返回 500；采样时占用 14 个连接 | 15 条全部建立；空闲采样时占用 0 个连接 |
| 重复轮询：100 条空闲 SSE，第一轮对照 | 普通 API P95 **762.64 ms**；SSE SQL **201.37 次/秒** | P95 **244.79 ms**；SSE SQL **52.29 次/秒** |
| Redis 唤醒：100 条 SSE，5 个 Run 持续输出 | 事件提交到 SSE 发帧 P95 **994.07 ms**；普通 API P95 **424.40 ms** | 发帧 P95 **33.76 ms**；普通 API P95 **65.91 ms** |
| Redis 唤醒：100 条空闲 SSE，约 28 秒窗口 | SSE SQL **55.55 次/秒**；普通 API P95 **36.91 ms** | SSE SQL **14.32 次/秒**（降约 74%）；普通 API P95 **37.26 ms**，基本持平 |
| 输出中切走再切回 | 已生成文本在 5 秒断言窗口内未恢复 | 已生成文本恢复，新增量接在末尾；刷新也能重建已有文本 |

各行使用对应修复的独立基线。性能数据来自本机 Docker 隔离对照，发帧耗时在 ASGI 层测得，不代表浏览器端到端延迟或生产容量。功能恢复用例在 Edge 中使用受控 SSE 验证。另已验证 Redis 订阅断连时事件和终态仍可补读，重连后通知恢复。详见[轮询对照](docs/testing/sse-poll-benchmark-2026-11-04.md)、[Redis 唤醒与断连对照](docs/testing/sse-notify-benchmark-2026-11-04.md)和[会话切换回归](docs/testing/sse-thread-switch-recovery-2026-11-04.md)。

## 目录

```text
backend/
  app/
    api/                 HTTP、SSE、记忆、上下文与工作区接口
    agent/
      checkpoint_cache/  可选 Checkpoint Redis 读取缓存
      context/           上下文预算、摘要、支线与历史检索
      intent/            只读意图 Router 与类型化动作契约
      mcp/               内部 MCP 客户端
      memory/            画像、工作笔记、结构化记忆及召回治理
      middleware/        Agent 中间件
      runtime/           LangGraph 执行、Run 调度与恢复
      sandbox/           用户级沙箱、稳定代理与文件路由
      skills/            内置技能与用户技能不可变版本
      state/             集中图定义、编译器与事务生命周期
      subagents/         专业角色、持久子任务及审核交接
      tools/             Runtime 工具与能力控制
    mcp_tools/           独立内部 MCP Server 与业务契约
    maintenance/         独立维护、历史版本切换及缓存安装
    models/              ORM 与领域模型
    reliability/         错误分类、有界重试、限流与熔断
    repositories/        PostgreSQL 仓储
    services/            PDF、MinerU、切片、检索、摄取及 Worker
    workspaces/          项目、材料、草稿、候选、编译与文件版本
    main.py              FastAPI 入口
  alembic/versions/       数据库增量迁移
  scripts/               记忆维护、评测等独立脚本
  tests/
web/
  app/                   Next.js 页面
  components/            对话、写作、记忆等工作台组件
  e2e/                   Playwright 场景
deploy/
  nginx.conf             网关
  sandbox/               沙箱镜像与独立部署说明
  recent-smoke/          最近功能隔离真实冒烟
  compose.*.yml          各专项隔离验收编排
docs/
  plans/                 阶段与专项计划
  phases/                阶段实施记录
  changes/               专项变更与边界
  testing/               验证结论及复现证据
docker-compose.yml       本地应用编排
AGENTS.md                项目实施规范与阶段事实源
```

## 快速启动

### Docker Compose

需要 Docker Compose、可用的聊天/Embedding 服务，以及论文解析所需的 MinerU 网络访问。普通 Compose 包含 PostgreSQL、RabbitMQ、Redis、Qdrant、数据库迁移、内部 MCP、后端、独立论文 Worker、前端和 Nginx；OpenSandbox 单独部署。

1. 复制 `backend/.env.example` 为 `backend/.env`，填写 `CHAT_API_KEY`、`CHAT_BASE_URL`、`CHAT_MODEL` 和 `EMBEDDING_*`。
2. 生成至少 32 字符的随机 `MCP_INTERNAL_SECRET`，在 `backend/.env` 和项目根目录 `.env` 中设置相同值。Compose 插值读取 shell 或根目录 `.env`，只写入 `backend/.env` 不够。不要提交密钥。
3. 在根目录 `.env` 设置随机、URL 安全的 `RABBITMQ_PASSWORD`（如 `secrets.token_hex(24)`）。Compose 统一构造各进程的连接地址；本地拆分运行则需在 `backend/.env` 配置对应的 `RABBITMQ_URL`。已有 broker 修改环境变量不会自动轮换账号密码。

```powershell
Copy-Item backend/.env.example backend/.env
python -c "import secrets; print(secrets.token_urlsafe(48))"
# 配置好两个 .env 文件后，在项目根目录启动
docker compose up -d --build
```

已有数据的环境应先备份并阅读下方升级说明：Compose 的 migration 服务及后端启动命令会执行数据库升级，启动不是只读检查。

| 服务 | 地址 |
| --- | --- |
| 工作台 | <http://localhost:8080> |
| 研究对话 | <http://localhost:8080/chat> |
| API readiness | <http://localhost:8080/api/v2/health> |

`/api/v2` 是保留的 HTTP 契约前缀，后端内部已移除 `app.v2` 命名空间。

### HTTP 网关限流

**设计。** Compose 通过 `8080` 暴露应用入口，FastAPI 不发布宿主机端口。[OpenResty 网关](deploy/nginx.conf) 在转发 `/api/v2/` 前拦截超额请求，避免请求先占用后端资源。页面加载、任务提交和 SSE 重连都可能在短时间内集中发生，因此用令牌桶允许一定突发，同时限制持续请求速率。

[Redis Lua 脚本](deploy/gateway/token_bucket.lua) 用 Redis 自己的时钟按经过时间补充令牌，保留小数余额，桶满后停止累积。普通请求要同时通过全局桶和来源 IP 桶；登录、注册和任务提交还要通过各自的额外桶。一次原子操作检查所有适用的桶，每个桶都有令牌才各扣一个；任一桶不足就不扣任何额度，并返回需要等待的时间。多个网关实例连接同一个 Redis 时共享这些额度。

以下配置可在项目根目录 `.env` 覆盖（速率单位为次/秒）：

| 范围 | 速率配置（默认值） | 桶容量配置（默认值） |
| --- | --- | --- |
| 所有 API 请求共享 | `GATEWAY_GLOBAL_RATE`（100） | `GATEWAY_GLOBAL_BURST`（200） |
| 每个来源 IP | `GATEWAY_IP_RATE`（20） | `GATEWAY_IP_BURST`（60） |
| 每个 IP 的登录/注册、任务提交两组独立额度 | `GATEWAY_SENSITIVE_RATE`（2） | `GATEWAY_SENSITIVE_BURST`（8） |

**实际效果。** 任务组包括创建、恢复和重试 Run、编译以及文件上传。假设全局桶和 IP 桶都还有额度，同一 IP 在任务桶满时可瞬间提交 8 次；之后额度按每秒 2 个令牌补充。令牌不足时，网关在请求到达 FastAPI 前返回 JSON `429`（`rate_limited`）和 `Retry-After`。成功受理的 Run 继续使用现有持久队列；超额请求不入队。

- **SSE：** 建连时扣令牌，事件推送不逐条计费。每个网关实例允许同一 IP 同时打开 12 条事件流，第 13 条返回 `429`（`too_many_streams`），已有连接继续接收事件。
- **Redis 故障：** 受保护的 API 返回 `503`（`gateway_unavailable`）。轻量存活探针 `/api/v2/health/live` 和页面静态资源不走令牌桶；会访问多个依赖的 `/api/v2/health` 仍受保护。

网关默认以实际连接来源地址计数，不使用客户端提供的转发头。如果部署在另一层代理后面，应在 [网关配置](deploy/nginx.conf) 中设置可信代理的真实 IP 规则再启用对外流量。内部 MCP 的配额仍由 `SERVICE_PROTECTION_*` 独立控制。

**验证结果（2026-11-04）。** 用真实 Redis、OpenResty 和模拟上游做了隔离验证：将突发额度设为 8，并发发送 32 次请求到令牌桶，恰好放行 8 次；任一桶不足时，其他桶的余额保持不变。HTTP 联调验证了超额请求不会到达上游，伪造转发头无法绕过配额，SSE 正常流式返回并限制第 13 条连接，以及 Redis 停止后的 `503` 和存活探针行为。本次验证未运行完整 Compose 部署或生产压测，默认额度可按正常页面流量和共享 IP 的用户数调整。

### 本地拆分运行

先启动 PostgreSQL 16、RabbitMQ 4.4、Redis 和 Qdrant，并在 `backend/.env` 中使用对应本机地址。使用 Python 3.11+ 虚拟环境安装依赖；本地默认压缩预处理需要 Ghostscript，Windows 可通过 `GHOSTSCRIPT_EXECUTABLE` 指定可执行文件路径，也可显式选择 `PDF_PREPROCESS_STRATEGY=split_only`。

```powershell
# 终端 1，从项目根目录开始
Set-Location backend
python -m pip install -e ".[dev]"
alembic upgrade head
uvicorn app.mcp_tools.server:app --port 8001
```

```powershell
# 终端 2，从项目根目录开始
# backend/.env 中设置 MCP_INTERNAL_URL=http://127.0.0.1:8001/mcp
Set-Location backend
uvicorn app.main:app --reload --port 8000
```

```powershell
# 终端 3，从项目根目录开始
Set-Location web
npm ci
npm run dev
```

本地前端为 <http://localhost:3000>，通过 Next.js rewrite 访问 `http://127.0.0.1:8000/api/v2`；可用 `API_PROXY_URL` 覆盖后端地址。MCP 应先于后端就绪。默认 `ENABLE_WORKERS=true`，后台摄取和 Run 消费随后端启动。

## 配置与能力开关

完整示例见 [backend/.env.example](backend/.env.example)，配置定义见 [config.py](backend/app/config.py)。环境变量可覆盖文件配置；Compose 为容器注入内部数据库、Redis、Qdrant 和 MCP 地址。

| 配置 | 用途与默认边界 |
| --- | --- |
| `CHAT_API_KEY / CHAT_BASE_URL / CHAT_MODEL` | 聊天服务；支持按 `SEARCH_MODEL / READ_MODEL / ANALYSE_MODEL / WRITING_MODEL` 覆盖角色模型 |
| `EMBEDDING_API_KEY / EMBEDDING_BASE_URL / EMBEDDING_MODEL` | 向量服务；`EMBEDDING_DIM` 未设置时启动探测维度 |
| `RERANK_ENABLED / RERANK_MODEL / RERANK_URL` | 可选召回后重排，默认关闭；模型默认 `qwen3.7-text-rerank`。`RERANK_API_KEY` 留空复用向量服务 key；不改变 embedding 或已有向量。服务保护开启时须提供 `rerank` 配额 |
| `POSTGRES_URL / REDIS_URL / QDRANT_URL` | 持久化与检索依赖 |
| `RUN_EVENT_WAKEUP_CHANNEL` | Redis Pub/Sub 的 SSE 唤醒频道，默认 `agent_run:events:wakeup:v1`；与任务队列独立 |
| `RABBITMQ_URL / RABBITMQ_PASSWORD` | 本地运行配置 URL；默认 Compose 用根目录环境中的密码构造两个进程的相同连接地址 |
| `TASK_QUEUE_HEALTH_TIMEOUT_SECONDS / TASK_QUEUE_BACKLOG_WARNING_SECONDS` | broker 探针默认 3 秒超时；Outbox 等待年龄默认 900 秒告警，正常延迟不阻断 readiness |
| `MCP_INTERNAL_URL / MCP_INTERNAL_SECRET` | 内部工具服务地址与共享鉴权密钥；API/Worker/MCP 须同步升级至 contract 4 |
| `ALLOW_ANONYMOUS_DEFAULT_USER` | 代码默认 false，示例文件为本地开发设为 true；多人环境须关闭并通过注册/登录建立 HttpOnly Cookie 会话 |
| `ENABLE_WORKERS / ACCEPT_NEW_RUNS` | Worker 与新 Run 准入；独立维护时均关闭，并实际停止相关进程 |
| `SANDBOX_ENABLED / SANDBOX_USER_ENABLED` | 均默认 false；用户级沙箱需同时开启并完成独立部署 |
| `INTENT_ROUTER_MODE` | 默认 `off`，在新 Run 入队时固定。设为 `on` 后依次用规则、本地 CPU 分类器和大模型识别意图。校验缺少的必要参数时暂停追问 |
| `INTENT_ROUTER_CPU_MODEL_PATH` | 可选的 CPU 模型 JSON 路径。配置后由 Run Worker 加载，未配置或加载失败时未命中的请求直接交给大模型 |
| `CONTEXT_MANAGEMENT_ENABLED` | 默认 false；启用上下文压缩、历史检索与支线管理前须校准实际模型窗口和预算 |
| `CHECKPOINT_CACHE_ENABLED` | 默认 false；先独立安装版本表/触发器，PostgreSQL 仍为唯一事实源 |
| `SERVICE_PROTECTION_ENABLED` | 默认 false；启用限流/熔断前必须配置完整的正配额及 Redis 依赖 |

CPU 路径先用整句规则识别寒暄、已选论文或项目材料的总结、明确篇数和主题的检索，以及已选论文对比。规则未命中时，字符 2–3 gram TF-IDF 与逻辑回归先找两个候选领域，再比较领域内意图。检索保留用户原写法的主题和明确篇数。对比至少需要两篇已选论文，明确说“两篇”时本轮选中数量也须为两篇。分数或候选分差不足、槽位不明确以及复合请求由原有大模型识别，结果统一进入上下文和槽位校验。 [架构参考](https://blog.csdn.net/weixin_29053067/article/details/171830749)

从 `backend` 目录训练并评估一个开发模型。

```powershell
python -m pip install -e '.[intent-cpu-training]'
python scripts/train_intent_cpu.py --output intent-cpu.json --holdout tests/fixtures/intent_router/holdout.jsonl
```

`--train` 默认为项目的合成开发集，可改用相同格式的独立标注数据。模型以 JSON 导出，Run Worker 只需要可读取的权重文件。设置 `INTENT_ROUTER_MODE=on` 和 Worker 可见的 `INTENT_ROUTER_CPU_MODEL_PATH` 后重启 Worker，使新请求使用该模型。

使用补齐原生英文样本的分组数据训练并导出 CPU 模型时，从 `backend` 执行 `python scripts/benchmark_intent_cascade.py --dataset v2 --export-cpu --output intent-cpu-v2`。将输出目录中的 `intent-cpu.json` 配置给 Worker 即可使用新权重。

`--dataset v3` 增加针对低置信度请求的训练变体，并使用复核过两条标注的回归集。可用 `--recorded-model` 复用上一轮采集的模型输出。 [训练补充与标注复核](docs/testing/intent-cascade-review-2026-12-10/README.md)

针对实验与兜底领域的 V4 权重通过 `python scripts/benchmark_intent_focus.py --export-cpu --output intent-cpu-v4` 训练和导出。脚本同时在独立分组留出集上对照 V3 与 V4，仅执行 CPU 评测。 [分组评测](docs/testing/intent-cascade-focus-v4-2026-12-10/README.md)

V5 按 V4 低置信度样本补充训练数据，用 `python scripts/benchmark_intent_focus.py --suite v5-regression --export-cpu --output intent-focus-v5` 导出权重。脚本同时保存原始错例、补充训练数据和回归结果。 [V5 样本审计](docs/testing/intent-cascade-focus-v5-2026-12-10/README.md)

结构化记忆按项目持久配置 **`off → shadow → on`**，默认 off。shadow 只记录诊断，不改变模型输入；Qdrant 只返回候选标识，最终权限、版本、状态及有效期回查 PostgreSQL。输入提取在后台逐事件处理，子 Agent 不写长期记忆。遗忘停止长期召回并抑制旧来源，原始会话和审计继续保留。

持久化失败不自动回退内存；测试可显式注入内存实现。Redis Checkpoint 缓存故障回源 PostgreSQL，不能用缓存掩盖数据库故障。缓存仍需数据库版本查询，小/中等快照的现有测量未显示延迟收益，保持默认关闭。

论文上传上限默认 50 MiB；MinerU 每批不超过 **10,000,000 字节 / 20 页**，预处理后按连续页拆分。正文切片目标 3000、硬上限 6000 字符，索引证据文本上限 8000 字符。论文正文摄取无旧 parser fallback；项目材料入口沿用独立读取链路。见 [MinerU 变更记录](docs/changes/2026-10-30-mineru-parsing.md)。

## 写作工作区、记忆与沙箱

会话固定项目并使用稳定 `thread_id`；Checkpoint 是新会话历史事实源。同会话 Run 排队，用户级执行锁协调工作区任务。只读材料、草稿引用和研究讨论可在沙箱关闭时使用。

草稿和正式正文沿用不可变版本机制。写作任务固定草稿、基础版本、技能和指令；候选合并后由用户整体接受。正文通过 MCP 按需读取，章节笔记保存思路、进度和待办。手动“编译 PDF”入口目前暂停，保留已有 PDF、日志和下载；Agent 编译需要明确范围的执行授权，不能据独立编译成功推定完整写作链路通过。

用户级沙箱使用稳定逻辑绑定和持久文件，活跃续约、空闲回收。默认每实例 1 CPU / 1 GiB，全局最多两个实例；主任务按用户串行、最多两个专业子任务并行推理，沙箱命令串行。子任务只获得授权输入及独立输出目录；`/memories/` 为 PostgreSQL StoreBackend 虚拟路由，不是沙箱磁盘。未知命令结果须核对，不自动重放。

启用前阅读 [Sandbox 部署说明](deploy/sandbox/README.md)。后端与 OpenSandbox Server 的存储白名单须对应同一真实绝对路径，项目目录应使用持久存储。普通 Compose 的命名卷配置不能直接视作独立 Server 可访问的宿主路径。本机曾在用户明确授权下启用特定部署，不改变仓库默认关闭及阶段未完成的结论。

用户技能 ZIP 根目录须包含带 `name`、`description` frontmatter 的 `SKILL.md`；上传后核对文件/hash 清单、确认激活，再为项目启用。技能版本不可变，缺少预装依赖时拒绝激活，不在执行期间联网装包。学校 Starter 模板仍为格式草案，完整学校模板验收待完成。

详见 [专业协作记录](docs/phases/phase-25.md)、[结构化记忆记录](docs/phases/phase-26.md)、[章节记忆说明](docs/changes/2026-10-25-chapter-memory.md) 和 [上下文管理记录](docs/changes/2026-10-29-context-management.md)。

## 主要 API

完整请求/响应以本地拆分运行时的 <http://localhost:8000/docs> 为准。

| Method | Path | 说明 |
| --- | --- | --- |
| POST | `/api/v2/auth/register`、`/api/v2/auth/login` | 注册与 Cookie 登录 |
| POST | `/api/v2/papers/upload` | 上传 PDF，返回 202 并排队摄取 |
| GET | `/api/v2/papers`、`/api/v2/papers/{paper_id}` | 论文列表与详情 |
| GET | `/api/v2/papers/{paper_id}/graph` | 关系子图 |
| GET/POST | `/api/v2/workspaces` | 项目列表与创建 |
| GET/PUT | `/api/v2/workspaces/{project_id}/draft` | 草稿快照与不可变修订保存 |
| POST | `/api/v2/workspaces/{project_id}/draft/accept` | 整体接受草稿为正式版本 |
| GET/POST | `/api/v2/threads` | 会话列表与创建 |
| PATCH/DELETE | `/api/v2/threads/{thread_id}` | 会话更新、归档/恢复；归档后逻辑删除 |
| GET | `/api/v2/threads/{thread_id}/messages` | 固定 Checkpoint 快照的历史分页 |
| POST | `/api/v2/threads/{thread_id}/runs` | 幂等提交 Agent Run |
| GET | `/api/v2/runs/{run_id}` | Run 状态 |
| POST | `/api/v2/runs/{run_id}/resume`、`/api/v2/runs/{run_id}/cancel` | 恢复审批/补充信息或取消 |
| GET | `/api/v2/runs/{run_id}/events`、`/api/v2/runs/{run_id}/events/stream` | 事件补拉与 SSE |
| GET | `/api/v2/runs/{run_id}/tool-operations` | 工具操作与未知结果核对 |
| GET/POST | `/api/v2/memory/entries` | 结构化记忆列表与创建 |
| POST | `/api/v2/memory/search` | 受治理记忆检索 |
| GET/PUT | `/api/v2/memory/projects/{project_id}/mode` | 项目记忆模式 |
| GET | `/api/v2/threads/{thread_id}/context` | 上下文预算与整理状态 |
| POST | `/api/v2/threads/{thread_id}/context/compact` | 幂等提交手动整理 Run |
| GET | `/api/v2/sandbox` | 用户级沙箱状态 |
| GET/PUT | `/api/v2/profile` | 研究画像 |
| GET | `/api/v2/health` | readiness |

## 数据升级与独立维护

当前 Alembic head 为 **`0018_context_history`**。已有部署升级前，应备份数据库和工作区文件、核对当前 revision，并协调后端、Worker、MCP 与前端版本。

```powershell
# backend 目录；在已核对的目标数据库执行
alembic current
alembic upgrade head
```

近期迁移包括 `0012_phase23_drafts`、`0013_phase24_sandbox`、`0014_phase24_subtasks`、`0015_persistent_compile`、`0016_tool_execution_claim`、`0017_structured_memory` 和 `0018_context_history`。数据库结构升级不会自动完成历史记忆导入、向量索引初始化、文件目录迁移或能力模式切换。

当前继续保留 **`agent-state-v1`**、已有会话、笔记、正文与项目数据。阶段 21 的旧版本会话清理是独立、本地开发/验收维护流程，不能作为普通升级步骤执行；阶段 22–26 不要求清空既有历史。特殊维护需求见 [阶段 21 记录](docs/phases/phase-21.md)。

Checkpoint 缓存需在维护窗口显式运行 `python -m app.maintenance.checkpoint_cache install`，再启用配置并重启；普通启动不安装触发器。结构化记忆导入/索引、上下文历史回填、用户目录复制均有独立流程，见相应实施记录，不随升级自动执行。

## 验证与已知限制

按修改范围选择测试，先核对测试依赖和进程环境变量；部分测试要求显式隔离数据库/Redis，不能指向应用数据。以下是定向回归示例，并非本次 README 更新执行结果：

```powershell
# backend 目录；解析与证据切片
python -m pytest tests/test_mineru.py tests/test_mineru_ingestion.py tests/test_semantic_chunking.py tests/test_structured_chunk_evidence.py -q
```

```powershell
# web 目录
npx tsc --noEmit
npm run build
# Playwright 需先准备浏览器；按专项配置和用例选择环境
npm run test:e2e -- e2e/phase26-memory.spec.ts
```

近期证据及边界：

| 范围 | 已记录结果与限制 |
| --- | --- |
| [10 月 31 日真实冒烟](docs/testing/recent-features-smoke-2026-10-31.md) | 隔离 PostgreSQL 16、Redis、Qdrant、MCP 与真实模型；基本问答、手工记忆语义召回/遗忘、短历史整理队列、重启历史恢复通过。资料子任务已完成并获主审核，但主 Run 最终交付失败，整体未通过；记录了预算、意图修订反复变化及消息时间展示问题，需修复后复验 |
| [工具调用可靠性](docs/testing/tool-call-reliability-2026-10-29.md) | 有真实写进程硬退出、双 API/MCP、Redis 通知恢复与 SSE 回放证据；成功研究任务的完整故障恢复和真实供应商故障仍待验收 |
| [Checkpoint 缓存](docs/testing/checkpoint-cache-acceptance-2026-10-29.md) | 40 项离线/既有定向回归、9 项真实 PostgreSQL/Redis 检查通过；不代表端到端性能提升，默认关闭 |
| [长期记忆](docs/testing/phase26-memory-2026-10-29.md) | 离线治理、索引、召回及浏览器回归；10 月 31 日补充真实手工条目召回证据，后台提取质量、历史导入和数据切换仍待验收 |
| [上下文管理](docs/testing/context-management-offline-2026-10-29.md) | 离线预算、治理、恢复及浏览器回归；短历史真实整理仅证明安全跳过和队列幂等，长历史摘要质量仍待验证 |
| [意图识别](docs/changes/2026-10-30-intent-recognition.md) | 离线识别/恢复及浏览器回归，简单真实问答已有证据；人工校对金标、准确率目标及完整协作链路待验收 |
| [MinerU](docs/changes/2026-10-30-mineru-parsing.md) | 一页合成 PDF 的真实协议/模型冒烟；复杂论文、批次矩阵、真实入库检索与压缩质量尚未完成验收 |
| [用户级沙箱](docs/testing/phase24-acceptance-2026-10-17.md) | 部分真实生命周期、隔离与中文编译通过；手动编译授权问题及故障恢复未整体通过，后续修正见阶段 24 和专项记录 |

真实冒烟复现入口见 [deploy/recent-smoke/README.md](deploy/recent-smoke/README.md)，会调用真实供应商，仅用于独立环境。测试数量存在交叉覆盖，不合计为全量测试通过数。本 README 不推断本机正在运行的应用已升级至最新源码或迁移版本。

### 应用并发压测（2026-11-04）

在本机隔离 Docker 环境（4 个逻辑 CPU，单 API 和单 MCP 进程）分档压测，使用真实 PostgreSQL 16、Redis 7、Qdrant 和 MCP 协议；embedding 由本地固定响应模拟。下表的 P95 包含超时，吞吐只计成功请求。

| 场景 | 并发 | 成功 / 请求 | 成功请求/秒 | P95 |
| --- | ---: | ---: | ---: | ---: |
| 已鉴权的论文列表 | 64 | 512 / 512 | 125.02 | 1.39 s |
| 异步 Run 提交，独立会话 | 64 | 128 / 128 | 59.06 | 1.85 s |
| 异步 Run 提交，同一会话、成对重复 | 64 | 128 / 128 | 59.41 | 1.95 s |
| RAG 混合检索（`search_chunks`） | 8 | 24 / 24 | 5.38 | 1.60 s |
| RAG 混合检索（`search_chunks`） | 16 | 1 / 48 | 0.04 | 8.06 s |

64 并发档中，独立会话提交产生 128 条 Run 和持久投递记录；同会话的 128 次请求按幂等键合并为 64 条 Run 和 64 条持久投递记录。**RAG 在 16 并发档有 47 次超时（97.92%），因此停止继续升压。** 该档采样时，15 个连接均停在未结束的 MCP 工具事务中，已达到该进程连接池上限；工具在持有外层事务时还需获取连接读取 BM25，是优先排查的瓶颈。

本次是小语料短时压测，未经过网关限流，Run 只测到持久提交，未测 Worker 消费或真实模型生成。64 并发通过仅适用于表中的 API 场景。[方法与复测步骤](docs/testing/concurrency-benchmark-2026-11-04.md) · [各档原始数据](docs/testing/concurrency-benchmark-2026-11-04.json)

### 性能与可靠性复测（2026-11-05）

将上次短时采样补为每档连续发请求 15 秒的闭环负载，并加入真实 API/MCP 进程硬重启、Redis 停机恢复演练。独立 Docker VM 为 4 个逻辑 CPU、约 7.76 GiB 内存；使用真实 PostgreSQL/Redis/Qdrant/MCP、本地 embedding 桩和合成小语料。下表成功 QPS 按包含在途收尾的总耗时计算，P95 包含错误和超时，单请求期限为 8 秒。

| 场景 | 并发 | 成功 / 请求 | 成功 QPS | 错误率 | P95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 已鉴权的论文列表 | 1 | 1462 / 1462 | 97.41 | 0% | 12.80 ms |
| 已鉴权的论文列表 | 16 | 2065 / 2065 | 136.84 | 0% | 130.65 ms |
| 已鉴权的论文列表 | 64 | 1979 / 2020 | 128.11 | 2.03% | 3254.48 ms |
| 异步 Run 持久提交 | 16 | 1036 / 1036 | 68.12 | 0% | 286.54 ms |
| 异步 Run 持久提交 | 64 | 1059 / 1059 | 66.81 | 0% | 2329.37 ms |
| RAG 混合检索 | 1 | 66 / 66 | 4.38 | 0% | 244.30 ms |
| RAG 混合检索 | 4 | 91 / 91 | 5.89 | 0% | 845.84 ms |
| RAG 混合检索 | 8 | 81 / 81 | 5.12 | 0% | 1817.41 ms |
| RAG 混合检索，初轮短档 | 16 | 32 / 32 | 5.90 | 0% | 3035.98 ms |
| RAG 混合检索，持续补测 | 16 | 75 / 75 | 4.49 | 0% | 5305.16 ms |
| RAG 混合检索，受限升压 | 32 | 2 / 64 | 0.11 | 96.88% | 8462.07 ms |

**较长窗口暴露了论文列表在 64 并发时的 41 次超时，不能据此前短时零错误结果宣称该档稳定可用。** 两档 Run 提交的 2095 个成功响应均有对应 Run 和持久投递记录；此吞吐只表示入队前的数据库持久提交速度。

RAG 的 16 并发短档与持续补测本轮均无错误，但持续补测 P95 已达 5.31 秒；上一轮该档的大量超时未在本轮复现，不能据此判定问题已修复。32 并发、64 次请求中有 62 次超时，并采样到 15 条工具事务占用连接，达到 MCP 进程连接池上限。RAG 高并发瓶颈仍存在；32 并发是有限请求数升压，不是 15 秒持续窗口。

| 可靠性场景 | 本轮结果 |
| --- | --- |
| HTTP 与 MCP 权限隔离 | 4 次跨用户资源访问返回 404，匿名和伪造 Cookie 各返回 401；1 次 MCP 身份越权被拒绝 |
| 提交幂等与冲突 | 32 并发重复提交 64 次，只产生 1 条 Run 和 1 条持久投递记录；同键不同输入返回 409 |
| SSE 分页与断线续读 | 205 条事件完整读取；第 97 条断开后补读 108 条，无丢失、无重复，并收到终态 |
| 事务回滚 | 回滚事件通过 API 不可见 |
| API/MCP 硬重启 | 原会话 Cookie、Run、幂等键、108 条待续读事件和持久投递记录可继续使用 |
| Redis 停机 | 直接读 API 返回 200、持久提交返回 202、readiness 返回 503；SSE 补读新增事件 5/5，提交到 HTTP 接收 P95 为 476.86 ms |
| Redis 恢复 | readiness 恢复，停机期间的提交重放仍为同一 Run；SSE 新增事件 10/10，提交到 HTTP 接收 P95 为 7.83 ms |

网关限流、Worker 消费、运行中模型任务恢复、真实模型首字/完成耗时和 token/费用未在本轮测试；可靠性场景通过不等于长期可用率或生产容量达标。[详细方法和结果](docs/testing/performance-reliability-2026-11-05.md) · [原始 JSON](docs/testing/performance-reliability-2026-11-05.json)

### 论文入库改造与前后对照（2026-11-05）

入库链路将上传改为 1 MiB 缓冲落盘和增量 SHA-256；PDF 检查及分批放入受监督的 spawn 子进程，批次直接写磁盘。独立解析队列与后续 enrich → persist → index 队列通过事务 Outbox 交接，使用 PostgreSQL 共享额度和固定批次消费者，默认同时解析两篇、每篇两批、全局最多四批。解析产物按引用持久化并按序合并，减少全文和 PDF 批次在内存中的堆积。

以提交 `a12a638` 的解析、入库和 Redis 消费实现为基线，其余切分、模型适配和索引代码保持相同。在 4 CPU、约 7.76 GiB 的隔离 Docker 环境中，两版使用**完全相同的两份约 15 MB、各 80 页 PDF**，每篇四批，真实 PostgreSQL/Redis/Qdrant；MinerU 和模型使用相同 HTTP 替身。主场景按旧→新→新→旧运行，每个远端批次固定等待 30 秒。

| 指标 | 改造前 | 改造后 |
|---|---:|---:|
| 两篇全部 ready，总耗时两轮平均 | 259.99 s | **129.12 s，缩短 50.3%** |
| 远端批次同时在途峰值 | 1 | 4 |
| 两份上传全部接受，平均耗时 | 0.85 s | 5.40 s |
| 上传父进程 RSS 峰值增量，两轮平均 | 36.11 MiB | 6.02 MiB |
| 父进程及 PDF 子进程树 RSS 峰值，两轮最大 | 341.72 MiB | 766.23 MiB |
| 远端立即完成的补充场景，总耗时各一轮 | **40.44 s** | 101.29 s |

六轮均完成两篇入库、8 个批次及 16 个 chunk，输入、全文及完整 chunk/metadata 哈希一致，无遗漏或重复页面标记，检索回查通过；新版额度均已释放。**收益适用于本次远端等待较长的负载。** 快任务在默认每分钟 6 次提交限速及进程/调度开销下反而更慢，且进程隔离提高了总 RSS，不能宣称所有文件都提速或总内存下降。

**取消提交限速后的估算（未实测）。** 如果仅取消每分钟 6 次的提交限速，保留最多四批在途、每秒两次状态查询及 3 秒轮询间隔，基于相同八批负载的现有时间线，预计如下：

| 场景 | 旧版实测 | 新版保留限速实测 | 新版取消提交限速估算 |
|---|---:|---:|---:|
| 远端立即完成 | 40.44 s | 101.29 s | 30～45 s，预计接近旧版 |
| 每批远端等待 30 秒 | 259.99 s | 129.12 s | 85～100 s，预计仍明显快于旧版 |

因此，“取消后与旧版差不多”仅指快速返回场景的估计，不能推广到等待较长的场景。新版快速场景首批到末批提交实际间隔约 71 秒，提交限速是主要约束；该等待与其他工作部分重叠，不能从总耗时直接扣除 71 秒。进程启动、预处理、状态持久化及后续入库开销仍存在。以上仅为受控负载推算，未取消当前配置或执行复测，也未验证真实 MinerU 额度与排队影响。

计时覆盖服务层接受文件到两篇 ready，不包含上传 HTTP/认证、multipart 或网关；结果不代表真实 MinerU/模型吞吐、1 GiB 资源验收或查询检索改善。容量监控的 Decimal 序列化错误仍待修复。未切换普通应用数据或部署。[对照方法与完整结果](docs/testing/ingestion-ab-2026-11-05.md) · [原始数据与源码哈希](docs/testing/ingestion-ab-2026-11-05.json)

### RabbitMQ 统一后的性能复测（2026-11-06，删除旧适配前的历史对照）

按上述 README 负载，在**当前同一份代码**上对比 Redis Streams 与 RabbitMQ，使用独立 PostgreSQL / Redis / RabbitMQ / Qdrant。论文输入仍为两份各 80 页、约 15 MB 的 PDF，MinerU、模型及 Embedding 使用固定响应替身。

| 负载 | Redis Streams | RabbitMQ |
| --- | ---: | ---: |
| 两篇入库，每批远端等待 30 秒，各两轮平均 | 131.36 s | 128.09 s |
| 两篇入库，远端立即完成，各一轮 | 98.65 s | 100.90 s |
| 128 个 Run 实际完成及交付，六路并发，各一批 | 51.97 s / 2.46 Run/s | 55.19 s / 2.32 Run/s |
| 16 并发 Run 持久准入，15 秒发压 | 66.27 QPS | 58.50 QPS |
| 64 并发 Run 持久准入，15 秒发压 | 63.46 QPS | 58.17 QPS |

六轮论文入库的输入、全文、chunk/metadata 哈希一致，真实检索回查及额度回收通过。两侧各 128 个 Run 均完成并交付，模型各调用 128 次，终态 PostgreSQL Checkpoint 全部可回读；RabbitMQ 组没有创建 Redis 任务流。入库耗时差异约 ±2.5%，Run 单批 RabbitMQ 多耗时约 6.2%；样本有限，**没有显示换用 RabbitMQ 会带来整体性能提升**。

API 组沿用原口径关闭 Worker，只测持久准入；成功的 2006 / 1822 个 Run 均有数据库及 outbox 记录。RabbitMQ 健康检查因刻意缺少消费者返回 503，未将其记为完整就绪通过。权限、幂等、205 事件 SSE 续传、API/MCP 重启及 Redis 停机恢复通过，额外验证了 RabbitMQ 停机时持久入队与恢复幂等。

64 并发论文列表有失败（Redis 1/1691、RabbitMQ 2/1597）；RAG 16 并发固定 32 次请求分别有 31 / 0 次超时，两侧仍观察到空闲事务堆积。检索不经过任务队列，不能将该单轮差异视为 RabbitMQ 修复了 RAG。解析容量监控的 Decimal 序列化问题仍存在。未切换普通应用或既有数据，测试项目已清理。[完整方法、限制及结果](docs/testing/rabbitmq-performance-2026-11-06.md) · [入库原始数据](docs/testing/queue-transport-ingestion-2026-11-06.json) · [Run/API 原始数据](docs/testing/queue-transport-application-2026-11-06-v3.json)

### 入库切片抽查（2026-11-15）

复核 2026-11-06 RabbitMQ 入库实验的 `fast-rabbit` 运行产物。样本为合成 PDF `AB retrieval source 0`，抽查其第 2 条切片（`chunk_index=1`，ID 后缀 `:c0001`）。[运行报告](docs/testing/queue-transport-ingestion-2026-11-06.json) 记录该文档完成入库，共 8 条切片。本次复核使用已有产物，未重新执行入库。

| 核对项 | 对应文件与片段 | 结果 |
| --- | --- | --- |
| 原文与标题 | [merged.md](test-results/queue-transport-performance-2026-11-06/runs/fast-rabbit/parsed/f4845f756b2f61b558b97b4375e2ca0a080e1147629574a2f8c4dc35c03a0543/merged.md) 第 45 行为 `# Results`，第 47 行为 `The controlled fixture preserves all source page labels.`，第 50 行进入同级 `# Method`。 | 正文属于一级标题 `Results`。该样本无父级标题或下属小节。 |
| 切片正文与章节归属 | [prepared.json](test-results/queue-transport-performance-2026-11-06/runs/fast-rabbit/ingestion/6745c54a-e173-4703-bc63-468f470fcb58/prepared.json) 中的 `paper.chunks[1]` 和 `paper.chunk_metadata[1]`。 | 正文与原文逐字一致，`chapter_path=["Results"]`、`section="Results"` 与标题一致。 |
| 主题前缀 | 同一条记录的 `context_prefix` 为 `This section describes the synthetic retrieval concurrency fixture.` | 符合合成测试文档的背景，但未标明文档标题或 `Results` 章节，也未概括保留全部源页标签这一结果。 |

该轮使用解析和模型替身，`fast-rabbit.models.log` 为空。以下为根据保存的切片和当前源码重建的 Embedding 输入片段，省略文档、切片、章节三行 ID。序列化逻辑见 [semantic_chunking.py](backend/app/services/semantic_chunking.py#L334)，批量请求的 `input` 见 [vector_store.py](backend/app/services/vector_store.py#L188)。这次抽查未取得该切片的 HTTP 请求正文，也未覆盖多级章节归属。

```text
Chapter: Results
Type: text
Table ID: none
Image ID: none

This section describes the synthetic retrieval concurrency fixture.

The controlled fixture preserves all source page labels.
```

### 问答引用回溯抽查（2026-11-15）

抽查 2026-11-03 实际完成的 `retrieval_research_1`，Run ID 为 `9577723e-12ef-4884-93ae-927c0de56f4e`。问题要求从内部论文库检索 Dense BM25 Hybrid Retrieval 的合成测试论文，依据原文简述检索方法并附引用。

- **答案与证据**。答案中的“组合稠密语义嵌入与 BM25”和“用 RRF 合并两路排序”共用一个切片引用。其 `evidence_id` 等于 `chunk_id`，后缀为 `:ca9e8b3f230167135151:c0000`。保存的切片证据包含原句 “Reciprocal rank fusion merges both ranked lists.”。论文元数据另用 `paper:<paper_id>` 引用。[运行记录](docs/testing/unified-followup-2026-11-02/live-final18-ready.json#L13260)
- **引用回填与回读**。MCP 证据带 `paper_id`、`chunk_id`、标题、片段和章节等元数据。结构化研究模式校验证据 ID，并用工具证据回填来源字段。可用 `read_chunk` 按 `chunk_id` 从 PostgreSQL 回读解析正文，并核对所属论文。[MCP 实现](backend/app/mcp_tools/business.py#L27) · [答案校验](backend/app/agent/runtime/core.py#L1230)
- **界面定位与验证范围**。来源卡片的标题链接打开 `/library/{paper_id}`，仅在有 `location` 时显示位置文字。本例章节为“未命名章节”，Markdown 行位置字段为 `0–7`，起止页码均为空。聊天界面没有切片跳转或原文高亮。本次抽查对照了保存的答案和证据片段，未重跑问答或独立复核 PDF 页码。[来源卡片](web/components/ChatAnswer.tsx#L56)

## 项目阶段

阶段 1–17 已完成，详见 [阶段记录目录](docs/phases/)。后续阶段状态以 [AGENTS.md](AGENTS.md) 和各实施记录为准。

| 阶段 | 状态与主要待验收范围 | 文档 |
| --- | --- | --- |
| 18 内部 MCP | 进行中；持续集成验收、完整容器部署与剩余故障演练 | [计划](docs/plans/phase-18.md) · [记录](docs/phases/phase-18.md) |
| 19 持久 Sandbox 与写作工作区 | 进行中；完整写作链路及学校模板 | [计划](docs/plans/phase-19.md) · [记录](docs/phases/phase-19.md) |
| 20 会话 Checkpoint 与项目工作笔记 | 进行中；完整持久恢复及既定维护验收 | [计划](docs/plans/phase-20.md) · [记录](docs/phases/phase-20.md) |
| 21 集中 Agent 图与 Run 状态机 | 进行中；实际部署/迁移和独立维护流程验收 | [计划](docs/plans/phase-21.md) · [记录](docs/phases/phase-21.md) |
| 22 统一研究对话 | 进行中；完整材料/权限、队列及工作区链路 | [计划](docs/plans/phase-22.md) · [记录](docs/phases/phase-22.md) |
| 23 写作工作台与研究对话展示 | 进行中；真实隔离、编译与应用全链路 | [计划](docs/plans/phase-23.md) · [记录](docs/phases/phase-23.md) |
| 24 用户级持久沙箱与异步工作区 | 进行中；完整生命周期、故障恢复及编译授权 | [计划](docs/plans/phase-24.md) · [记录](docs/phases/phase-24.md) |
| 25 主 Agent 治理与专业协作 | 进行中；真实模型任务最终交付、持久恢复及写作/实验角色全链路 | [计划](docs/plans/phase-25.md) · [记录](docs/phases/phase-25.md) |
| 26 长期记忆召回与治理 | 进行中；真实提取质量、历史导入、索引维护及数据切换 | [计划](docs/plans/phase-26.md) · [记录](docs/phases/phase-26.md) |

上下文管理、Checkpoint 缓存、工具可靠性、意图识别和 MinerU 为近期专项变更，未新增已完成阶段。更多记录见 [docs/changes](docs/changes/) 与 [docs/testing](docs/testing/)。
