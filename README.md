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
| 数据 | PostgreSQL 16（业务表、Checkpoint、Store）、Redis Streams、Qdrant dense / BM25 sparse |
| 模型 | 独立 `CHAT_*` / `EMBEDDING_*` 配置；示例采用 DeepSeek 和百炼 `qwen3.7-text-embedding-flash` |
| PDF | 论文正文使用 MinerU；PyMuPDF 用于 PDF 校验及兼容解析，Ghostscript 用于预处理 |
| 工具与执行 | 独立内部 MCP Server，可选 OpenSandbox 1.1.1 |
| 验证 | pytest、FastAPI TestClient、Playwright |

```text
论文 PDF
  → 校验、原件 SHA-256 去重、持久化上传记录、Redis 排队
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

需要 Docker Compose、可用的聊天/Embedding 服务，以及论文解析所需的 MinerU 网络访问。普通 Compose 包含 PostgreSQL、Redis、Qdrant、数据库迁移、内部 MCP、后端、前端和 Nginx；OpenSandbox 单独部署。

1. 复制 `backend/.env.example` 为 `backend/.env`，填写 `CHAT_API_KEY`、`CHAT_BASE_URL`、`CHAT_MODEL` 和 `EMBEDDING_*`。
2. 生成至少 32 字符的随机 `MCP_INTERNAL_SECRET`，在 `backend/.env` 和项目根目录 `.env` 中设置相同值。Compose 插值读取 shell 或根目录 `.env`，只写入 `backend/.env` 不够。不要提交密钥。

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

先启动 PostgreSQL 16、Redis 和 Qdrant，并在 `backend/.env` 中使用对应本机地址。使用 Python 3.11+ 虚拟环境安装依赖；本地默认压缩预处理需要 Ghostscript，Windows 可通过 `GHOSTSCRIPT_EXECUTABLE` 指定可执行文件路径，也可显式选择 `PDF_PREPROCESS_STRATEGY=split_only`。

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
| `POSTGRES_URL / REDIS_URL / QDRANT_URL` | 持久化与检索依赖 |
| `MCP_INTERNAL_URL / MCP_INTERNAL_SECRET` | 内部工具服务地址与共享鉴权密钥；API/Worker/MCP 须同步升级至 contract 4 |
| `ALLOW_ANONYMOUS_DEFAULT_USER` | 代码默认 false，示例文件为本地开发设为 true；多人环境须关闭并通过注册/登录建立 HttpOnly Cookie 会话 |
| `ENABLE_WORKERS / ACCEPT_NEW_RUNS` | Worker 与新 Run 准入；独立维护时均关闭，并实际停止相关进程 |
| `SANDBOX_ENABLED / SANDBOX_USER_ENABLED` | 均默认 false；用户级沙箱需同时开启并完成独立部署 |
| `INTENT_ROUTER_MODE` | 默认 `off`，显式 `on` 后启用只读识别；配置在新 Run 入队时固定，识别结果不授予执行权限 |
| `CONTEXT_MANAGEMENT_ENABLED` | 默认 false；启用上下文压缩、历史检索与支线管理前须校准实际模型窗口和预算 |
| `CHECKPOINT_CACHE_ENABLED` | 默认 false；先独立安装版本表/触发器，PostgreSQL 仍为唯一事实源 |
| `SERVICE_PROTECTION_ENABLED` | 默认 false；启用限流/熔断前必须配置完整的正配额及 Redis 依赖 |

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
