# 论文助手

AI/ML 论文知识管理助手：上传 PDF、解析文本、提取结构化标签，写入 Postgres
关系图谱和 Qdrant 混合索引，再通过 LangGraph Agent 完成实验建议、证据引用和
可审批研究任务，并在持久化项目工作区中逐段编写、确认和管理论文正文。

当前阶段 18–23 均在进行中，真实环境验收与维护切换仍有未完成项，见下方项目阶段记录。

阶段 23 已实现多文件写作工作台、不可变草稿、候选合并、手动编译 Run、Markdown 和研究时间线。
部署前需执行增量迁移 `0012_phase23_drafts`；真实沙箱与完整应用验收尚未通过，保持默认关闭。
实现和验证边界见 [阶段 23 记录](docs/phases/phase-23.md)，独立部署见 [Sandbox 说明](deploy/sandbox/README.md)。

研究入口已统一为 `/chat`，原实验建议与 Agent 页面跳转至此。新会话须绑定论文项目，
支持页内创建项目、流式回答、实验卡片、材料引用及会话归档恢复。完整正文编辑继续使用草稿页。
外部检索默认关闭；当前 MCP contract 3 要求后端和工具服务同步部署。
草稿正文作为按修订固定的长期事实源，通过内部 MCP 按需读取；工作笔记按章节记录进展、
思路与待办，不复制正文。实现与使用边界见 [章节记忆说明](docs/changes/2026-10-25-chapter-memory.md)。
旧实验建议 POST 返回 410，改用 thread/Run API。
阶段 22 计划与验收范围见 [计划](docs/plans/phase-22.md) 和 [实施记录](docs/phases/phase-22.md)。

## 功能

- PDF 上传、解析、去重和异步摄取
- 标签提取：方向、方法、数据集、创新点、实验结果
- Postgres 关系表：`papers / directions / methods / paper_relations`
- Qdrant dense + BM25 sparse 混合检索，RRF 融合
- 实验建议工作台：检索、图谱上下文和结构化报告
- LangGraph Agent：Function Calling、Tool Governance、Approval、Resume、Cancel
- SSE 事件流、append-only Run 事件和启动补拉
- 研究画像：全局画像和 thread 画像，写入 LangGraph Store
- 异步 Run、artifact 下载、幂等结果投递和交付状态
- Cookie 会话认证、多用户资源归属校验
- 多工具审批、信息补充中断和动态工具披露
- 内部 MCP Server：11 个工具统一发现与调用，包含只读项目材料、固定修订草稿读取，持久化操作和绑定审批
- 论文写作工作区：项目材料、章节任务、候选稿确认、正式正文版本与恢复
- 稳定会话 Checkpoint、同会话持久 Run 队列和只读历史分页
- 项目工作笔记：人工编辑、不可变 revision、来源追踪与独立更新重试
- 集中 Agent 图与 Run 转移规则，事务状态变更及审计事件
- 用户技能不可变版本与可选 OpenSandbox 离线执行（默认关闭）
- Next.js 工作台：论文库、详情、图谱、建议、Agent、草稿、画像

## 技术栈

- 后端：FastAPI、Python 3.11+、SQLAlchemy async、Alembic
- Agent：LangGraph、LangChain、DeepAgents 只读历史 facade、OpenAI 兼容模型
- 持久化：Postgres（含 LangGraph Checkpoint/Store）、Redis Streams、Qdrant
- 可选执行环境：独立部署的 OpenSandbox
- PDF：PyMuPDF
- 前端：Next.js、React 19、Tailwind CSS、lucide-react
- 测试：pytest、FastAPI TestClient、Playwright

## 目录

```text
backend/
  app/
    api/                 FastAPI 路由
    agent/
      mcp/               MCP 客户端集成
      memory/            历史读取、上下文预算、画像与项目工作笔记
      middleware/        通用 Agent 中间件
      runtime/           LangGraph 执行、Run 调度与恢复
      skills/            内置技能与用户技能版本管理
      state/             集中图/转移定义、编译器与事务生命周期入口
      subagents/         子 Agent 委派与执行
      tools/             工具注册与内部工具
    models/              ORM 与领域模型
    mcp_tools/           独立内部 MCP Server、业务契约、执行与维护切换
    maintenance/         独立停机维护与会话版本切换
    repositories/        Postgres 仓储
    services/            PDF、摄取、检索、推荐和 Worker
    workspaces/          项目、材料、正文版本、候选稿与沙箱集成
    prompts/             提示词
    main.py              应用入口
  alembic/               Postgres migration
  tests/
web/                      Next.js 工作台
deploy/nginx.conf        网关配置
deploy/sandbox/          可选沙箱镜像与独立部署说明
deploy/compose.phase21-acceptance.yml
                         隔离 PostgreSQL 16 验收环境
docker-compose.yml       本地 Compose 编排
docs/
  plans/
  phases/
AGENTS.md                项目实施规范
```

## 快速启动

先复制 `backend/.env.example` 为 `backend/.env` 并配置模型与 embedding。
生成至少 32 字符的随机 `MCP_INTERNAL_SECRET`，同时配置给 MCP 和 backend。
Compose 从 shell 环境或根目录 `.env` 读取该变量，不能只放在 `backend/.env`。
可用 `python -c "import secrets; print(secrets.token_urlsafe(48))"` 生成密钥；不要提交密钥。

```bash
docker compose up -d --build
```

入口：

- 工作台：`http://localhost:8080`
- API：`http://localhost:8080/api/v2`
- FastAPI 直连：`http://localhost:8000/api/v2/health`

`/api/v2` 前缀作为既有 HTTP 契约保留，不再对应后端内部的 `v2` 包。

本地拆分运行前需启动 Postgres、Redis 和 Qdrant；在独立 Python 虚拟环境中安装后端依赖：

```bash
cd backend
python -m pip install -e ".[dev]"
alembic upgrade head
uvicorn app.mcp_tools.server:app --port 8001
# 另一个终端；backend/.env 中 MCP_INTERNAL_URL=http://127.0.0.1:8001/mcp
# 在 backend 目录执行
uvicorn app.main:app --reload --port 8000
```

前端在第三个终端启动（以下从项目根目录执行）：

```bash
cd web
npm install
npm run dev
```

本地前端默认使用 `http://localhost:3000`。已有数据的部署需先阅读下方维护切换说明；
`alembic upgrade head` 只升级数据库结构，不会迁移旧图或清理旧会话。

MCP 必须先启动。客户端握手和当前 11 项契约校验失败时，Agent 不启用本地业务工具回退。
移除旧 `MCP_SERVERS` 和 `MCP_TOOL_ALLOWLIST` 配置；第一版只支持自己的内部 Server。
共享论文库保持原语义。关系写入要求运行中的自有 Run 和绑定参数摘要的用户审批，
子 Agent 只读。部署切换、回滚和真实验收步骤见 [阶段 18 实施记录](docs/phases/phase-18.md)。

## 主要 API

| Method | Path | 说明 |
|---|---|---|
| POST | `/api/v2/papers/upload` | 上传 PDF 并排队摄取 |
| GET | `/api/v2/papers` | 论文列表 |
| GET | `/api/v2/papers/{paper_id}` | 论文详情 |
| DELETE | `/api/v2/papers/{paper_id}` | 删除论文 |
| GET | `/api/v2/papers/{paper_id}/graph` | 关系子图 |
| POST | `/api/v2/recommendations` | 已停用（410），请使用会话 Run |
| PATCH | `/api/v2/threads/{thread_id}` | 重命名、归档或恢复会话 |
| POST | `/api/v2/threads` | 创建 thread |
| GET | `/api/v2/threads` | thread 列表 |
| GET | `/api/v2/threads/{thread_id}/messages` | 固定 Checkpoint 快照的历史分页 |
| POST | `/api/v2/threads/{thread_id}/runs` | 创建 Agent Run |
| GET | `/api/v2/runs/{run_id}` | Run 状态 |
| POST | `/api/v2/runs/{run_id}/resume` | 审批或补充信息后恢复 Run |
| POST | `/api/v2/runs/{run_id}/cancel` | 取消 Run |
| GET | `/api/v2/runs/{run_id}/events` | 事件补拉 |
| GET | `/api/v2/runs/{run_id}/events/stream` | SSE 事件流 |
| GET/PUT | `/api/v2/profile` | 研究画像 |
| GET | `/api/v2/health` | readiness |

## 核心流程

```text
上传 PDF
→ 保存文件
→ 写入 Postgres Upload/Paper
→ Redis Stream 排队
→ 后台解析与标签提取
→ 写 Postgres 关系和 Qdrant dense + sparse
→ 状态变为 ready

用户提问
→ 固定项目会话与持久 Run 队列
→ 稳定 thread_id 的 Checkpoint + 项目笔记
→ LangGraph Agent 按需检索、读取材料或执行授权任务
→ 工具治理、审批、证据校验
→ 结构化报告或待确认候选稿
→ 独立结果交付与笔记更新
```

## 配置

复制 `backend/.env.example` 为 `backend/.env`，至少配置：

```text
EMBEDDING_API_KEY
EMBEDDING_BASE_URL
EMBEDDING_MODEL
CHAT_API_KEY
CHAT_BASE_URL
CHAT_MODEL
POSTGRES_URL
REDIS_URL
QDRANT_URL
MCP_INTERNAL_URL
MCP_INTERNAL_SECRET
```

本地单用户开发可显式启用匿名默认用户：

```text
ALLOW_ANONYMOUS_DEFAULT_USER=true
```

多人使用时应关闭匿名模式，通过 `/api/v2/auth/register` 或
`/api/v2/auth/login` 建立 HttpOnly Cookie 会话。

`ENABLE_WORKERS` 控制后台 Worker，`ACCEPT_NEW_RUNS` 控制新 Run 准入；
独立维护进程要求两者均为 `false`，同时实际停止 API/Worker 并完成旧任务与沙箱核对。
持久化依赖初始化失败不会自动回退到内存；测试可以显式注入内存实现。

## 测试

```bash
cd backend
python -m pytest -q
```

前端类型、构建与阶段 20 浏览器回归：

```powershell
# web 目录；浏览器回归使用已安装的 Edge
npx tsc --noEmit
npm run build
$env:PHASE20_BROWSER_CHANNEL='msedge'
npm run test:e2e -- e2e/phase20.spec.ts
```

阶段 21 的隔离 PostgreSQL 16 验收入口：

```powershell
# 项目根目录
docker compose -f deploy/compose.phase21-acceptance.yml up -d --wait
# 切换到 backend 目录，使用已安装依赖的 Python 环境
Set-Location backend
$env:PHASE21_POSTGRES_TEST_URL='postgresql+asyncpg://phase21_test:phase21_test@127.0.0.1:25432/phase21_test'
python -m pytest tests/test_phase21_postgres.py -q -rs
```

该测试只使用隔离验收数据库和随机 schema，不能指向应用数据库。
2026-10-15 补验收：定向回归 **344 passed、1 skipped**，新增技能/沙箱适配器/Linux runner
**87 passed**，真实 PostgreSQL 16.15 验收 **21 passed**。前端类型、构建及 6 项模拟 API
浏览器回归通过；真实 MCP/模型/Redis/SSE 的 5 个场景分别通过。完整部署、OpenSandbox
Server、维护清理等仍待完成；范围与复现命令见
[阶段 18–21 测试记录](docs/testing/phase-18-21-2026-10-15.md)。
本机容器补验收目前受 C 盘空间耗尽、Docker 镜像解包文件系统只读阻塞。

## 项目阶段

阶段 1 至阶段 17 已完成。详细阶段记录见 `docs/phases/`。

| 阶段 | 当前状态与待验收事项 | 文档 |
| --- | --- | --- |
| 18 内部 MCP | 进行中；真实协议与 PostgreSQL 16 事务已验证，完整容器部署及进程故障演练待完成 | [计划](docs/plans/phase-18.md) · [实施记录](docs/phases/phase-18.md) |
| 19 写作工作区与沙箱 | 进行中；版本数据库、技能、Linux runner 已验证，完整 Server 链路与学校模板待验收 | [计划](docs/plans/phase-19.md) · [实施记录](docs/phases/phase-19.md) |
| 20 会话与工作笔记 | 进行中；真实 Checkpoint/Store 定向验收已通过，进程恢复和维护切换待完成 | [计划](docs/plans/phase-20.md) · [实施记录](docs/phases/phase-20.md) |
| 21 集中状态机 | 进行中；真实 PostgreSQL 16 状态/审计事务验收已通过，本地维护清理待完成 | [计划](docs/plans/phase-21.md) · [实施记录](docs/phases/phase-21.md) |

## 阶段 19 论文写作工作区

工作区提供持久化论文项目、不可变候选/正式版本、用户技能版本管理和可选的
OpenSandbox 离线执行能力。
在 Agent 页选择项目，添加材料，指定章节与范围；任务执行授权和正文接受分别确认。

沙箱默认 `SANDBOX_ENABLED=false`。启用前需按
[独立部署说明](deploy/sandbox/README.md)准备 Linux、专用镜像和共享持久路径。
OpenSandbox Server 固定 1.1.1，控制面默认 `http://127.0.0.1:8090`，与业务后端分开安装。
后端 `SANDBOX_STORAGE_ROOT` 与 Server 的存储白名单必须指向同一真实绝对路径；
`WORKSPACE_STORAGE_DIR` 位于该目录下的 `projects`。不要把工作区目录设置为临时 artifact 目录。
工作区相关迁移为 `0006_workspaces`、`0007_workspace_skills`；隔离 PostgreSQL 16 迁移与
版本验收已通过，应用环境迁移及完整写作链路仍待完成。

用户技能 ZIP 根目录须有包含 `name`、`description` YAML frontmatter 的 `SKILL.md`；
可选 `manifest.json` 指定 `version`、`entry` 和 `requires`（预装依赖名称列表）。
上传后查看完整文件/hash 清单，确认激活，再显式为项目启用；历史版本可人工回滚。
缺少依赖时拒绝激活，不允许运行时联网或装包。

Starter 模板为 `ecust-public-2016-draft-v1`，依据学校2016年公开要求建立替代字体排版草案；
实际学校模板及格式验收仍待完成，沙箱真实隔离与完整写作链路尚未验收。
实施范围和已知限制见 [阶段 19 实施记录](docs/phases/phase-19.md)。


## 阶段 20 会话与工作笔记

新会话使用稳定 `thread_id` 保存完整 Checkpoint 历史，固定关联论文项目。
研究讨论可在沙箱关闭时读取笔记；只有显式写作、分析或编译任务进入工作区授权。
同会话任务串行排队，审批与信息补充保留 active run，排队输入不会提前进入模型。
`GET /api/v2/threads/{id}/messages` 返回 `{messages, checkpoint_id, next_cursor}`，
分页固定快照；独立消息 POST 已关闭，提交任务使用 Run API 和幂等键。

`/draft` 页面复用正文版本/候选确认，并提供项目工作笔记编辑、来源和 revision
历史。`/memories/` 是应用进程的 StoreBackend 虚拟路由，与沙箱磁盘无关。
笔记失败可以独立重试，不重新运行写作。人工修改优先；研究信息自动更新保留
未被人工撤销的历史约束，模型建议标记待确认，正式正文状态只取工作区记录。

会话与笔记迁移为 `0008_conversation_memory`、`0009_memory_updates`。旧会话不能用新主图
继续执行；当前代码的版本切换按阶段 21 维护流程进行，不在普通启动中清库。
阶段 20 的原维护入口及历史实施边界保留在其实施记录中。

真实环境尚未迁移或清理。验收入口和已知限制见 [阶段 20 实施记录](docs/phases/phase-20.md)。

## 阶段 21 集中图与 Run 生命周期

Agent 主图、子图、只读历史图模板、Middleware 顺序和 Run 转移规则统一定义于
`backend/app/agent/state/definitions.py`。Runtime 绑定实现，Run 状态通过锁定事务入口
修改，并与生命周期 revision 和审计事件共同提交。非法状态冲突返回 HTTP 409。
新会话图版本为 `agent-state-v1`，旧图不再执行；旧会话和项目笔记只能通过独立
维护清单清理，普通启动不会清库。阶段实施与尚未执行的真实验收见
[阶段 21 实施记录](docs/phases/phase-21.md)。

`state` 包保留原 `AgentState` 导入；`definitions.py` 为图边、路由优先级、钩子顺序与
Run 守卫的唯一来源，`compiler.py` 校验并绑定处理器，`lifecycle.py` 在调用者事务内
锁定权威记录并执行转移。修改 Middleware 顺序或增加路由必须调整集中定义。
本阶段不引入反思／评估循环。

迁移 `0010_agent_state` 增加生命周期 revision 并设置新会话版本默认值，
不自动改写既有会话版本。旧图、未知图和缺少版本的持久 Checkpoint 均不能执行。

## 本地旧会话维护切换

仅限本地开发／验收部署；清理所有用户的 `legacy`、`phase20-v1` 旧会话及关联
Checkpoint、Redis 项和 Run 产物，同时清理项目笔记、revision、更新任务与总览引用。
保留论文库、项目、正式正文版本、候选稿、材料、技能及独立用户画像。
笔记之后只根据现有工作区事实初始化，不从旧对话重建。

先停止 API/Worker 与准入，核对旧任务、未知操作和沙箱隔离，准备含本地部署范围的
维护证明。完整证明格式与故障恢复约束见 [阶段 21 实施记录](docs/phases/phase-21.md)。

```powershell
# backend 目录的独立维护进程；已完成实际停机与核对
$env:ACCEPT_NEW_RUNS='false'
$env:ENABLE_WORKERS='false'
python -m app.maintenance.phase21_cutover --dry-run phase21-manifest.json --maintenance-proof proof.json
python -m app.maintenance.phase21_cutover --apply phase21-manifest.json --maintenance-proof proof.json --progress phase21-progress.json
```

固定清单绑定数据库身份和对象 ID，不导出旧对话正文；未知版本、活跃任务、未知操作
或资源故障会停止清理。部分失败必须按原清单和进度文件核对恢复，不扩大删除范围。
当前尚未执行真实数据库迁移、实际会话／笔记清理或完整部署切换。
