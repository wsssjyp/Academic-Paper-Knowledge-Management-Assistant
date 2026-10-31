# 阶段 18 — 内部 MCP Server 实施记录

日期：2026-10-10。最新补验收：2026-10-15。
状态：实现、回归与 PostgreSQL 16 事务验收已落地，完整容器部署及进程故障验收待完成。
规划：[phase-18](../plans/phase-18.md)。不满足阶段完成标准，AGENTS.md 保持进行中。

## 2026-10-15 补验收

真实 PostgreSQL 16.15 的 3 项 MCP 持久幂等/审批/回滚测试通过。
真实 HTTP MCP、9 个工具、Embedding/混合检索/arXiv、模型 Run/Postgres Checkpoint、
Redis/SSE 的 5 个场景分别通过（首次前 4 项通过，SSE 夹具更新后单独通过）。
测试 Embedding 连接上限设为 30 秒以适应本机网络，生产 SDK 默认预算未修改。
该数据库由隔离 Ubuntu 测试容器安装，不代表原 Dockerfile 或完整 Compose 已通过。
完整结果、复现命令及剩余范围见 [阶段 18–21 测试记录](../testing/phase-18-21-2026-10-15.md)。
以下 2026-10-11 环境和待办为历史记录，PostgreSQL 16 事务缺口以本次结果补齐；阶段仍进行中。

补测全新镜像安装时发现多余的 `langgraph-store-postgres>=0.2.0` 依赖，已移除；
官方 `langgraph-checkpoint-postgres` 同时提供 Store。临时 Dockerfile 仅更换 APT/PyPI
镜像源后，依赖安装和应用 wheel 构建成功，但 Docker 最后解包镜像报只读文件系统，
Windows C 盘可用空间检查为 0.00 GB。未启动验收 Compose，未验证该新镜像中的新版
依赖兼容性；也未重启 Docker 或清理用户文件。完整容器部署仍未通过。

## 实际完成

- 9 个业务工具迁入独立 `app.mcp_tools`；官方 `mcp==1.27.0` Streamable HTTP
  支持 initialize、tools/list、tools/call、结构化结果、输出契约和错误码。
- Agent 的业务入口只注册发现到的 MCP 代理。两个本地控制工具为
  request_additional_info、delegate_subagent；子 Agent 继承父允许范围中的只读业务工具。
- 5 分钟内部签名凭证、数据库 Run/Thread 归属、运行状态、可见性和读写范围检查。
  共享论文库保持原语义，不在本阶段引入私有论文检索权限。
- Alembic 0005 新增 tool_operations/tool_approvals。操作 ID 绑定根 Run、执行 ID、
  tool_call_id，参数摘要防篡改，审批默认 24 小时，关系写入与成功结果同事务。
  业务边唯一约束解决不同操作对同一关系的重复写入，不覆盖原元数据。
- 响应丢失查询持久化结果。不可确认的写结果停止重试；读故障最多两次尝试。
  持续 MCP 故障使 Run 失败，不交给模型假装成功，不回退本地 handler。
- 每 Run 独立事件 sink 与 Runtime，执行结束释放实例。维护开关阻止新建、恢复、重试。
  cutover 命令中断旧非终态 Run 并持久化禁止恢复标记。
- Compose 独立 migration/mcp-tools 服务，MCP 不发布主机端口；backend readiness
  纳入完整 MCP 契约发现。README 与环境样例说明启动顺序和必需密钥。

## 修改文件

- `backend/app/mcp_tools/{arguments,business,contracts,security,server,cutover}.py`
- `backend/app/repositories/tool_operations.py`、`backend/app/models/orm.py`
- `backend/alembic/versions/0005_mcp_operations.py`
- `backend/app/agent/{mcp,tools,runtime,subagents}` 及 service/state/governance
- `backend/app/api/{runs,health}.py`、config、pyproject、`.env.example`
- `backend/tests/test_mcp_{protocol,boundaries,postgres}.py`
- `docker-compose.yml`、`README.md`、规划与本记录

## 验证与复查

- 后端全量回归：70 passed，3 skipped。真实 HTTP initialize/list/call 已通过，
  这些协议测试使用隔离业务与存储替身，不等同于真实 Postgres/Qdrant 集成。
- 最后变更定向回归：33 passed，3 skipped，包含新增维护入口、子权限和事件隔离测试。
- 新增边界用例覆盖 Run 取消/归属/切换、隐藏工具、子执行写入拒绝、审批人/摘要/
  期限检查、丢失响应恢复、有限重试、输出大小、维护开关、子权限继承与事件隔离。
- Alembic 离线 SQL 生成通过；Compose 配置展开通过。未实际应用数据库迁移。
- 真实 Postgres 测试仅在设置 TEST_MCP_POSTGRES_URL 后运行，创建随机隔离 schema，
  结束删除该测试 schema；没有生产数据库默认值。覆盖并发同操作、业务边去重、
  事务回滚、拒绝与过期审批、跨会话重放和切换标记持久化。
- 第一轮复查修复：重复队列消息不再重执行终态 Run、结果验证错误按契约错误处理、
  查询已失败 Run 的操作结果、移除遗留本地写入口、避免共享 sink、服务端事务超时。
- 第二轮复查补充：审批决定值校验、维护期开关同时阻止 resume/retry、Runtime 释放、
  迁移服务读取同一配置。未发现新的已知 P0/P1；真实环境行为仍待验收。

## 部署与维护切换

首次部署：配置模型、embedding 与随机 MCP_INTERNAL_SECRET（至少 32 字符），
Compose 的 shell 或根目录 `.env` 和服务端必须使用同一密钥。移除非空旧 MCP 配置。
`docker compose up -d --build` 按迁移、MCP、backend 顺序启动。
本地启动见 README；MCP /health/ready 和 backend /api/v2/health 都须成功。

从旧版本切换必须使用维护窗口，以下步骤尚未在当前机器执行：

1. 网关暂停新建/resume/retry 请求，让现有任务在约定时间内结束；旧版本没有开关时
   在网关阻断入口。新版本可用 ACCEPT_NEW_RUNS=false，修改环境后需重启生效。
2. 停止旧 backend 及所有独立 Worker，确认没有执行进程，再备份 Postgres 和 Redis。
   当前 Compose 的 Worker 随 backend 运行；只停浏览器不能满足该条件。
3. 构建新 backend 镜像，保持应用入口关闭，执行 `docker compose run --rm migration`。
4. 执行 `docker compose run --rm --no-deps -e ACCEPT_NEW_RUNS=false backend python -m app.mcp_tools.cutover --workers-stopped`。
   仅在 Worker 确已停止时使用该标志。
   命令不删除历史 Run、checkpoint 或审计表，重复执行不再处理已中断的旧 Run。
5. 启动 mcp-tools/backend，确认 9 项契约与健康状态，完成审批写入和故障冒烟。
   旧队列消息由新 execute 的状态检查忽略；旧非终态任务要求新建 Run。
6. 验收后恢复 ACCEPT_NEW_RUNS=true 和网关入口。

回滚：先进入维护状态，停止全部新执行，备份并保留 0005 表、关系结果和审计。
优先修复后前滚。若恢复旧镜像，必须隔离旧 Redis Run 消费流/消费组，防止旧 Worker
消费新旧挂起消息，并在网关禁止历史非终态 Run 的 resume/retry；旧镜像不认识切换标记。
不能直接启动旧 Worker 或执行 0005 downgrade 来实现回滚。先在测试环境验证再恢复入口。

## 尚未完成的真实验收

2026-10-11 已启动 Docker，并在独立测试环境完成以下真实验收：

最终全量回归：**83 passed，0 skipped，49.22 秒**（开启两个集成开关）。
包含 3 项真实 Postgres 事务测试和 5 项真实依赖/模型验收。
论文库数据是合成论文与 chunks，外部检索调用真实 arXiv；没有读取用户论文进行模型请求。

- Qdrant 1.13.2、Redis 7.4、Postgres 15.19；没有使用或修改用户已有 Redis、Qdrant 数据。
- 空库 Alembic 0001→0005 升级、真实数据库并发幂等、拒绝/过期审批和事务回滚。
- 9 项业务工具经过真实 HTTP MCP 调用，包括实际 embedding、混合检索、原文证据、
  图谱、关系写入，以及 arXiv 外部论文接口（不使用业务/storage 替身）。
- 数据库与 HTTP 边界：用户归属、隐藏工具、取消 Run、子执行写入拒绝。
- 写入提交后注入响应丢失，查询真实持久化结果；重建 MCP Server 后重放同操作，
  关系仅一条。此项重建的是 HTTP Server 实例与连接池，并非 OS 进程崩溃演练。
- 真正调用配置的 DeepSeek 模型完成 Run；确认 checkpoint/store 后端为 Postgres，
  MCP 工具收据、证据、最终结果和 Run 事件持久化。Windows 用 Selector 事件循环；
  Proactor 与 psycopg 不兼容，测试显式检查 backend，防止内存 fallback 掩盖失败。
- Redis Streams 真实发布/消费，SSE 按 after_seq 补拉、跨用户拒绝及并发 Run 事件隔离。
  SSE 使用 FastAPI ASGI 传输测试，MCP 使用真实 TCP HTTP 传输测试。
- 直连模型接口正常；默认 Windows 系统代理导致连接超时。本轮仅在测试进程设置
  NO_PROXY=*，没有修改全局代理或用户实际 `.env`。

发现并修复的产品缺陷：0001 默认用户 INSERT 缺少非空时间字段，且使用硬编码 app
schema；改用 ORM 表对应 schema 的 INSERT 并显式写入时间。0001 从当前 ORM 创建
表时排除 0005 所属表，避免新库升级重复建表。修改已由真实空库升级验证。
测试夹具补齐关系源论文，并确保并发任务在失败时结束及 cutover 使用隔离 schema。

新增 `backend/tests/test_mcp_live.py`，只在 TEST_MCP_HTTP_INTEGRATION=1 时运行，
强制使用 `/mcp_acceptance` 数据库和 mcp_acceptance 向量集合。专用依赖端口：
15432（Postgres）、16333（Qdrant）、16379（Redis）。这些测试包含少量真实模型请求。
`deploy/compose.mcp-acceptance.yml` 提供隔离 MCP/backend 容器编排，依赖上述专用服务；
Worker 和新 Run 接收关闭，端口只绑定 127.0.0.1。此编排尚未成功启动，不能视为通过。

复现测试（先准备专用依赖并在其数据库执行 Alembic upgrade head）：

```powershell
cd backend
$env:POSTGRES_URL = 'postgresql+asyncpg://paper:paper@127.0.0.1:15432/mcp_acceptance'
$env:POSTGRES_SCHEMA = 'app'
$env:TEST_MCP_POSTGRES_URL = $env:POSTGRES_URL
$env:QDRANT_URL = 'http://127.0.0.1:16333'
$env:QDRANT_COLLECTION = 'mcp_acceptance'
$env:REDIS_URL = 'redis://127.0.0.1:16379/0'
$env:TEST_MCP_HTTP_INTEGRATION = '1'
# 本机原系统代理不可达；仅在需要直连的测试终端使用。
$env:NO_PROXY = '*'
python -m pytest -q -p no:cacheprovider
```

本轮创建的临时依赖容器在验收后清理；用户已有容器、卷及实际配置保留。

阻塞：Docker Hub 大层下载持续无进展，backend 的 Python 基础镜像解析失败。
停止无进展的拉取后，使用已有 Debian 测试容器从签名 Debian 仓库安装 Postgres 15.19
完成事务验收；没有将其冒充目标 Postgres 16。原项目 Compose 仍缺少必需的
MCP_INTERNAL_SECRET，用户对 Qdrant 健康检查的修改已验证可执行并保持原样。

剩余必须补齐：

- 目标 Postgres 16、原 Dockerfile 镜像构建和 Compose 完整启动、readiness。
- 完整用户审批界面与子 Agent 委派端到端验证；当前真实 Server 边界和父 Run 已验证。
- 操作提交期间 OS 进程崩溃/重启演练，以及持续断服时完整 Run 的失败状态验证。
- 实际部署版本的维护窗口切换及回滚演练；当前数据库切换标记已验证。

沙箱、第三方 MCP、全队列恢复、总 Token/费用预算不属于本阶段。
子 Agent 使用有界内存 checkpoint，进程重启后可重做只读子任务，未承诺子图持久恢复。
完成以上验收再更新阶段完成状态。
