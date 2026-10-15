# 阶段 21 — Agent 主图与 Run 状态机集中化重构

日期：2026-10-14

状态：实施中；真实 PostgreSQL 16 状态/审计事务验收已通过，本地维护切换待完成。

## 2026-10-15 补验收

真实 PostgreSQL 16.15 的 6 项验收全部通过，包含实际迁移、状态与审计原子提交/回滚、
队列/归属、并发领取、完成/恢复竞争和权威事实守卫。后者使用显式 Checkpoint observation，
不能替代完整模型/沙箱恢复。数据库为隔离 Ubuntu 测试容器内安装，不是完整部署验收。
综合定向回归 **344 passed、1 skipped**；唯一跳过项为 Windows 无符号链接权限的维护路径检查。

详情见 [阶段 18–21 测试记录](../testing/phase-18-21-2026-10-15.md)。下文数据库不可用及
相关跳过数字保留为历史记录。没有执行应用旧会话/笔记清理，阶段保持进行中。

## 目标与边界

按 `docs/plans/phase-21.md` 将项目控制的图拓扑、路由优先级、Middleware 顺序、
Run 转移与守卫集中到 `agent/state/definitions.py`。保留合法业务流程与 HTTP 契约，
不增加反思或评估循环；其他业务状态机保持独立。阶段 18、19、20 的状态及既有
验收结论保持不变。

## 环境与实施限制

本轮知识图谱工具未提供，已针对相关源文件核对图边、路由、版本与 Run 状态写入点。
使用现有隔离 Python 环境 `C:/Users/easter/AppData/Local/Temp/paper-phase20-tests`，
实际版本为 LangGraph 1.2.14、DeepAgents 0.7.23、pytest 9.0.3。

Docker Linux engine 起初不存在；启动本机 Docker Desktop 后，Docker daemon 明确返回
`Docker Desktop is unable to start`。5432、15432、6379、8000、8001、8090 未发现监听。
没有反复启动、改变系统资源配置或修改用户 `.env`。真实 PostgreSQL 16 事务、并发、
迁移与恢复验收尚未执行；未生成真实数据库切换清单，未清理任何现有会话或笔记。

原工作区 `docker-compose.yml` 修改与未跟踪 `uploads/` 均保留。

## 实际实现

- `state.py` 改为包并兼容原 DTO 导入。`types.py` 定义不可变事实、图声明及 Run
  状态/事件；`definitions.py` 集中主图、子图、历史只读图模板、路由、控制与转移守卫。
- 主图固定前后置钩子顺序，采用 `before_thread_data` 等稳定语义节点标识；前后置
  均按注册顺序执行。Service 绑定具名实现，Runtime 不再自己添加边或覆盖顺序。
- 编译器验证缺失/重复节点、未知目标、正反向可达性和处理器/Middleware 绑定。
  条件路由保持审批、工具、已有回答验证、继续模型调用的优先级。
- 图版本唯一来源为 `GRAPH_VERSION = "agent-state-v1"`。Runtime 执行入口拒绝旧、
  未知及缺少版本的持久 Checkpoint；不存在旧图执行兼容模式。历史 facade 仍不可执行。
- `state/lifecycle.py` 在调用者事务中按 Thread、Run 顺序锁定权威记录，收集队列、
  归属、active Run、审批、Checkpoint/interrupt 与操作账本事实，通过集中守卫转移。
  元数据仓库接口移除 `status`；审计事件记录旧/新状态、触发事件和生命周期 revision。
- 新增 `0010_agent_state` 迁移，增加 Run lifecycle revision 并设置新会话图默认值；
  既有会话版本不自动改写，首次迁移排除后续阶段新增字段。
- 独立 `phase21_cutover` 只选择 `legacy` 和 `phase20-v1`；未知版本停止。通过本地
  部署证明、数据库身份和固定清单清理关联 SQL、Checkpoint、Redis、Store 与 Run 产物。
  项目工作笔记、revision、更新任务和总览清理；独立画像及项目/论文/正文/候选/材料/技能保留。
- 新增图、转移、结构约束、维护清理的离线测试，以及显式 opt-in PostgreSQL 16 验收入口。

## 验收边界

离线测试使用实际 LangGraph/DeepAgents API、内存 saver/store、脚本模型与定向故障
注入；这些结果不证明真实 PostgreSQL 事务、跨进程并发或跨资源清理成功。
真实验收和实际维护切换未完成，阶段维持进行中。

## 验证结果

最终综合定向回归：**344 passed，22 skipped，3 warnings**（18.21 秒）。

```powershell
# backend 目录，使用上述隔离环境的 Python
python -m pytest tests/test_phase21_graph.py tests/test_phase21_lifecycle.py tests/test_phase21_architecture.py tests/test_phase21_cutover.py tests/test_phase21_api.py tests/test_phase21_postgres.py tests/test_agent_runtime.py tests/test_phase17_runtime.py tests/test_phase20_runtime.py tests/test_phase20_history.py tests/test_phase20_queue.py tests/test_phase20_cutover.py tests/test_phase20_memory.py tests/test_memory.py tests/test_governance.py tests/test_mcp_boundaries.py tests/test_mcp_protocol.py tests/test_phase20_postgres.py tests/test_mcp_postgres.py tests/test_mcp_live.py -q -rs
```

覆盖主/子图与稳定钩子、非法图绑定、路由优先级、旧 Checkpoint 拒绝、Run 合法/非法
转移、API 409、审计、队列竞态、工具恢复、审批、历史、交付与笔记失败保留，以及
固定清理范围、未知日志拒绝、独立画像与工作区保留、部分失败恢复。MCP 协议测试
使用本地真实 HTTP 协议和模拟业务处理器；不证明实际模型或业务数据库链路验收。

22 项跳过具体为：阶段 21 PostgreSQL 16 测试 6 项、阶段 20 PostgreSQL 测试 7 项、
MCP PostgreSQL 测试 3 项、真实模型/业务链路测试 5 项，以及 Windows 无创建符号链接
权限的路径逃逸测试 1 项。不能登记这些检查为通过。警告为既有 Qdrant HTTP 密钥配置
及两个 WebSockets SDK 弃用提示；未改动用户环境配置。

首次综合回归中两处旧 MCP 测试 mock 缺少 saver/图类型字段，已补齐夹具并明确断言
子 Agent 类型及主 Runtime 克隆类型；修正后完整重跑上述范围通过。

`alembic heads` 返回 `0010_agent_state (head)`；隔离验收 Compose 的
`docker compose -f deploy/compose.phase21-acceptance.yml config --quiet` 和
`git diff --check` 均通过。未执行前端构建；本轮不修改前端。

## 2026-10-14 后续最小回归与服务探测

用户启动 Docker 后，执行状态机范围的定向回归：

```powershell
# backend 目录，使用同一隔离 Python 环境
python -m pytest tests/test_phase21_graph.py tests/test_phase21_lifecycle.py tests/test_phase21_architecture.py tests/test_phase21_api.py -q -rs
```

结果：**207 passed，14.94 秒**；本轮该范围没有失败或跳过，不包含真实数据库测试。

- Docker daemon 已可用，替代上文实施当时的不可用环境记录。
- 现有 Redis 返回 `PONG`。
- Qdrant `/healthz` 返回 HTTP 200，`/collections` 返回 `status=ok`、1 个 collection。
  容器仍标为 unhealthy，健康检查日志显示调用 `curl` 失败，原因为镜像中没有该命令；
  本轮仅探测，没有修改现有容器或用户的 Compose 配置。
- 当前 Docker 容器中没有 Postgres。尝试通过隔离验收 Compose 启动
  `postgres_phase21`，本机无 `postgres:16` 镜像，拉取进入分层下载但进度缓慢。
  为保持最小测试范围，短等待后主动中止拉取命令，测试容器未就绪。
  **6 项 PostgreSQL 16 验收尚未执行**，不能计为通过或 pytest 跳过。
- Neo4j 不属于当前 Postgres 关系图谱运行链路，本轮未操作 Neo4j。

本轮未迁移或清理应用数据，未执行模型/MCP/沙箱完整链路，阶段继续保持进行中。

## 有限审查与修复

按规范完成两轮只读审查，各发现一项 P1，均做了定向修复：

1. Sandbox 操作日志未绑定清单，可能删除未知副作用的核对凭据。现在 sandbox 与
   tool-execution 两类日志均绑定键/hash，只有明确 completed 的条目允许进入清单，
   新增或修改的日志拒绝清理；不再调用旧宽范围日志删除。
2. 后台交付可能用新图写旧 Checkpoint。现在候选查询限定当前 Thread 图版本，直接
   交付在锁内验证 Thread 和持久 Checkpoint 版本，并拒绝非 completed Run；拒绝时
   不投影/写入图、不改交付元数据、不释放 active Run。

相关回归包含上述路径；本轮未开启第三轮全面审查，没有已知未解决 P0/P1。
真实数据库及进程/跨资源验收未执行，不能据此宣称不存在尚未发现的问题。

## 真实验收与维护入口

基础设施恢复后，先运行独立 PostgreSQL 16 验收，禁止对应用数据库运行测试：

```powershell
# 项目根目录
docker compose -f deploy/compose.phase21-acceptance.yml up -d --wait
# backend 目录
$env:PHASE21_POSTGRES_TEST_URL='postgresql+asyncpg://phase21_test:phase21_test@127.0.0.1:25432/phase21_test'
python -m pytest tests/test_phase21_postgres.py -q -rs
```

该入口为每个测试分配随机 app/LangGraph schema，核对数据库身份和 PostgreSQL 16，
仅清理测试自身 schema。6 项场景覆盖真实迁移、状态/审计原子提交与回滚、归属/队列、
并发领取、完成与恢复竞争、权威 Checkpoint/interrupt/未知操作事实；后者注入明确
Checkpoint observation，不等同完整 Postgres saver、模型、MCP 或沙箱恢复验收。

实际切换必须先停止 API/Worker 与准入，核对并终止旧任务/沙箱，确认 active Run 标记
及所有未知操作已人工对账。维护证明沿用阶段 20 时间戳与具体停机/隔离证据，额外要求
`deployment_scope` 为 `local_development` 或 `local_acceptance`。

```powershell
# 独立维护进程；backend 目录，环境 ACCEPT_NEW_RUNS=false、ENABLE_WORKERS=false
python -m app.maintenance.phase21_cutover --dry-run phase21-manifest.json --maintenance-proof proof.json
python -m app.maintenance.phase21_cutover --apply phase21-manifest.json --maintenance-proof proof.json --progress phase21-progress.json
```

清单不导出旧对话正文。进度文件绑定清单，分步记录外部清理及最终 SQL 提交状态；
部分失败只能重用原固定清单对账重试，不能扩大删除范围。未知版本、活跃任务、未知
操作或资源失败时停止。新会话运行后笔记通过既有 `_ensure/_facts_patch` 仅从工作区
事实初始化，不恢复旧对话。尚未验证真实首次会话、真实旧数据删除/保留、跨资源失败
恢复、符号链接路径逃逸及完整部署切换。

## 主要修改文件

- `backend/app/agent/state/{__init__,types,definitions,compiler,lifecycle}.py`，删除旧 `state.py`。
- `backend/app/agent/{runtime/core.py,runtime/run_manager.py,service.py,subagents/executor.py,memory/history.py}`。
- `backend/app/{repositories/conversation.py,repositories/tool_operations.py,models/orm.py,api/runs.py,api/threads.py,mcp_tools/cutover.py}`。
- `backend/alembic/versions/{0001_initial.py,0010_agent_state.py}`。
- `backend/app/maintenance/phase21_cutover.py`、`deploy/compose.phase21-acceptance.yml`。
- `backend/tests/test_phase21_{graph,lifecycle,architecture,cutover,api,postgres}.py` 及受影响的旧队列/Runtime/MCP验收夹具。
- `README.md`、阶段计划、本实施记录及 `AGENTS.md`。

## 规范变更

AGENTS.md 将阶段 21 从已规划改为进行中并关联本实施记录，原因是用户要求启动实施。
后续开发应维护集中定义并通过事务入口更新 Run 状态；未通过真实验收和维护切换前
不得标记阶段完成，阶段 18、19、20 的验收缺口不自动关闭。
