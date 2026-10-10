# 阶段 18 — 内部 MCP Server 实施记录

日期：2026-10-10。状态：实现与本地回归已落地，真实环境验收待完成。
规划：[phase-18](../plans/phase-18.md)。不满足阶段完成标准，AGENTS.md 保持进行中。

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

当前 Docker Linux engine 未启动，Postgres/Redis/Qdrant 本地端口不可达，因此没有
运行 Compose 部署、真实迁移、真实业务集成和真实模型冒烟；未修改用户的实际 `.env`。

环境就绪后必须补齐：

- 专用 Postgres 执行 `python -m pytest -q tests/test_mcp_postgres.py`，并验证 Alembic 升级。
- 上传测试论文后，经真实 HTTP 分别调用 9 个业务工具，检查结果与 evidence。
- 用户审批/拒绝/过期、两个用户、取消 Run、子 Agent 和并发 Run 端到端验证。
- 提交后丢失响应与 MCP 重启故障注入：确认只有一条关系且结果可查询；持续断服 Run 失败。
- 实际运行维护切换及回滚演练；验证 SSE/事件归属；真实模型工具调用冒烟。

沙箱、第三方 MCP、全队列恢复、总 Token/费用预算不属于本阶段。
子 Agent 使用有界内存 checkpoint，进程重启后可重做只读子任务，未承诺子图持久恢复。
完成以上验收再更新阶段完成状态。
