# 论文助手

AI/ML 论文知识管理助手：上传 PDF、解析文本、提取结构化标签，写入 Postgres
关系图谱和 Qdrant 混合索引，再通过 LangGraph Agent 完成实验建议、证据引用和
可审批研究任务。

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
- 内部 MCP Server：9 个业务工具统一发现与调用，持久化操作和绑定审批
- Next.js 工作台：论文库、详情、图谱、建议、Agent、画像

## 技术栈

- 后端：FastAPI、Python 3.11+、SQLAlchemy async、Alembic
- Agent：LangGraph、LangChain、OpenAI 兼容模型
- 持久化：Postgres、Redis Streams、Qdrant
- PDF：PyMuPDF
- 前端：Next.js、React 19、Tailwind CSS、lucide-react
- 测试：pytest、FastAPI TestClient

## 目录

```text
backend/
  app/
    api/                 FastAPI 路由
    agent/
      mcp/               MCP 客户端集成
      memory/            长期记忆与画像中间件
      middleware/        通用 Agent 中间件
      runtime/           LangGraph Runtime 与 Run 生命周期
      skills/            技能模块占位
      subagents/         子 Agent 委派与执行
      tools/             工具注册与内部工具
    models/              ORM 与领域模型
    mcp_tools/           独立内部 MCP Server、业务契约、执行与维护切换
    repositories/        Postgres 仓储
    services/            PDF、摄取、检索、推荐和 Worker
    prompts/             提示词
    main.py              应用入口
  alembic/               Postgres migration
  tests/
web/                      Next.js 工作台
deploy/nginx.conf        网关配置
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

本地拆分运行：

```bash
cd backend
alembic upgrade head
uvicorn app.mcp_tools.server:app --port 8001
# 另一个终端；backend/.env 中 MCP_INTERNAL_URL=http://127.0.0.1:8001/mcp
uvicorn app.main:app --reload --port 8000

cd ../web
npm install
npm run dev
```

MCP 必须先启动。客户端握手和 9 项契约校验失败时，Agent 不启用本地业务工具回退。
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
| POST | `/api/v2/recommendations` | 生成实验建议 |
| POST | `/api/v2/threads` | 创建 thread |
| GET | `/api/v2/threads` | thread 列表 |
| POST | `/api/v2/threads/{thread_id}/runs` | 创建 Agent Run |
| GET | `/api/v2/runs/{run_id}` | Run 状态 |
| POST | `/api/v2/runs/{run_id}/resume` | 批准并恢复 Run |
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
→ Qdrant 混合检索
→ Postgres 关系上下文
→ LangGraph Agent
→ 工具治理、审批、证据校验
→ 结构化报告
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
```

本地单用户开发可显式启用匿名默认用户：

```text
ALLOW_ANONYMOUS_DEFAULT_USER=true
```

多人使用时应关闭匿名模式，通过 `/api/v2/auth/register` 或
`/api/v2/auth/login` 建立 HttpOnly Cookie 会话。

## 测试

```bash
cd backend
pytest -q
```

## 项目阶段

阶段 1 至阶段 17 已完成。详细阶段记录见 `docs/phases/`。

阶段 18 真实验收仍未完整完成。阶段 19 已开始实施，新增持久化论文写作工作区、
不可变候选/正式版本、用户技能版本管理和可选的 OpenSandbox 离线执行能力。
在 Agent 页选择项目，添加材料，指定章节与范围；任务执行授权和正文接受分别确认。

沙箱默认 `SANDBOX_ENABLED=false`。启用前需按
[独立部署说明](deploy/sandbox/README.md)准备 Linux、专用镜像和共享持久路径。
OpenSandbox Server 固定 1.1.1，控制面默认 `http://127.0.0.1:8090`，与业务后端分开安装。
后端 `SANDBOX_STORAGE_ROOT` 与 Server 的存储白名单必须指向同一真实绝对路径；
`WORKSPACE_STORAGE_DIR` 位于该目录下的 `projects`。不要把工作区目录设置为临时 artifact 目录。
新数据库迁移包含 `0006_workspaces` 和 `0007_workspace_skills`，本轮尚未执行迁移或验证。

用户技能 ZIP 根目录须有包含 `name`、`description` YAML frontmatter 的 `SKILL.md`；
可选 `manifest.json` 指定 `version`、`entry` 和 `requires`（预装依赖名称列表）。
上传后查看完整文件/hash 清单，确认激活，再显式为项目启用；历史版本可人工回滚。
缺少依赖时拒绝激活，不允许运行时联网或装包。

Starter 模板为 `ecust-public-2016-draft-v1`，依据学校2016年公开要求建立替代字体排版草案；
实际学校模板及格式验收仍待完成。测试按用户要求留到实现后，真实环境测试本轮不执行。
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

升级迁移为 `0008_conversation_memory`、`0009_memory_updates`。旧会话标为 legacy，
不能用新主图继续执行；清理必须独立停机维护，不在普通启动中清库。维护脚本
`python -m app.maintenance.phase20_cutover` 先按停机/沙箱隔离证明生成固定 ID 清单，
再按清单执行；保留论文项目、材料、技能、正文版本和独立用户资料。

真实环境尚未迁移或清理。验收入口和已知限制见 [阶段 20 实施记录](docs/phases/phase-20.md)。

## 阶段 21 集中图与 Run 生命周期

Agent 主图、子图、只读历史图模板、Middleware 顺序和 Run 转移规则统一定义于
`backend/app/agent/state/definitions.py`。Runtime 绑定实现，Run 状态通过锁定事务入口
修改，并与生命周期 revision 和审计事件共同提交。非法状态冲突返回 HTTP 409。
新会话图版本为 `agent-state-v1`，旧图不再执行；旧会话和项目笔记只能通过独立
维护清单清理，普通启动不会清库。阶段实施与尚未执行的真实验收见
[阶段 21 实施记录](docs/phases/phase-21.md)。
