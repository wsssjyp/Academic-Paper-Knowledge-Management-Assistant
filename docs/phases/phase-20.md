# 阶段 20 — 会话 Checkpoint 与项目工作笔记

日期：2026-10-12

状态：实施中；离线回归和真实 PostgreSQL Checkpoint/Store 定向验收通过，进程恢复与维护切换待完成。

## 2026-10-15 补验收

真实 PostgreSQL 16.15 的 7 项验收全部通过，覆盖空库/0007 至当前 head 迁移、SQL 幂等和
串行约束、Checkpoint 多轮只读分页、pending writes/失败任务、Store revision/哈希/prepared
恢复和笔记分步重试。测试脚本兼容 Windows Selector 循环，迁移预期改为当前 Alembic head。
实际数据库迁移仅针对隔离测试库；模型使用脚本，不据此登记完整业务恢复通过。

详情见 [阶段 18–21 测试记录](../testing/phase-18-21-2026-10-15.md)。下文 7 skipped 及环境
不可用是实施当时的记录，现由本轮结果补齐。旧会话维护清理及进程故障演练仍未执行。

## 实际完成内容

- Thread 固定用户/项目/graph_version，Run 持久 queue_sequence、幂等键、稳定用户消息 ID 和 Checkpoint 引用。
- 新会话以稳定 conversation thread_id 保存增量消息；禁止从旧消息表重建模型历史，独立消息 POST 返回 410。
- 新轮重置控制、预算、证据、审批、工具游标和结果；稳定系统消息每轮替换，完整原始消息保留。
- 主图分离模型与逐工具节点，每个工具结果有 Checkpoint 边界。工作区写工具另有稳定调用 ID 的 Store 结果账本：完成结果恢复原 receipt，未知结果拒绝自动重放；内部 MCP 写操作继续复用原持久幂等/审批绑定。
- 同会话以数据库 active-run 和独立会话执行 lease 串行；等待审批/补充信息保留 active-run，新请求只进入 SQL 队列。不同会话可并行，用户工作区执行锁与沙箱容量控制保留。
- 长期 advisory lock 使用独立 NullPool 连接，避免耗尽授权查询连接池。Worker 持续恢复扫描、分页对账及重新初始化依赖，SQL 队列可在 Redis 通知丢失后重新调度。
- 取消/失败补齐未配对工具结果并终止原中断；图终止失败时保留 active 标识，由协调器重试。恢复前在锁内重读 Run，终态任务不会重新排队。
- 完成、交付与笔记同步分别登记；交付异常保留 completed/pending，排队任务不阻塞前一结果交付，助手消息使用稳定 ID。
- 子 Agent 共享持久化 saver，通过 NamespaceSaver 固定父会话下的子任务 namespace。父图保留子任务引用，未返回的委派可从稳定调用 ID 找回；只读业务权限保留。
- HistoryReader 使用不可执行本地模型和最小 create_deep_agent，只公开 page/state/read。自定义节点 channel 的不可执行兼容图补齐任务、next 和 interrupt；pending writes 使用原生 reducer，不二次追加。
- 历史 DTO 支持 content blocks、工具调用/结果、父子任务、版本/产物引用，隐藏系统上下文和敏感元数据；分页绑定 Checkpoint 与消息 digest。
- 模型每次调用使用独立预算视图，完整工具组保留；有界增量摘要记录来源范围、版本和 Checkpoint ID，失败保留既有摘要。大工具结果另存认证产物引用，Checkpoint 中完整输出不删除。
- CompositeBackend 将 /memories/ 路由至用户 namespace 的 StoreBackend，默认路由拒绝访问。模型只获得当前项目笔记读取桥接，子 Agent 不获得笔记写入或 Shell 权限。
- 工作笔记具备不可变 revision、内容 hash、人工编辑 CAS、prepared/committed 对账和来源历史。未改动的栏目保持原归属，人工内容冲突保留并记录建议。
- MemoryUpdateMiddleware 自动加载固定项目笔记和实际正文版本事实；完成事件只登记独立任务。工作区候选、接受/拒绝、人工保存和恢复同事务登记来源事件。
- 更新 Worker 生成有来源的研究分节 patch；用户事实须引用实际输入，助手思路标记待确认，章节接受状态只取数据库。新约束保留此前主题/限制；旧任务重试不覆盖更新的研究来源。
- 项目笔记和用户总览分步骤提交，可独立恢复；有限退避重试仅更新笔记，不重新执行写作、业务工具或沙箱。漏登记事件由后台从完成账本补齐。
- /agent 提供项目绑定、Checkpoint 分页、工具折叠、子任务、中断恢复和独立排队请求；/draft 复用正文文件/候选/版本组件，并提供笔记编辑、来源、历史和同步重试。刷新与版本冲突保留未保存内容，正文保存期间锁定编辑控件。
- 独立维护脚本先生成固定 legacy ID 清单，再执行精确清理；要求停机、终态和沙箱隔离证明，保留论文库、项目、材料、正文版本、候选稿、技能和用户独立资料。没有在普通启动中清库。

## 主要修改文件

- `backend/app/agent/{state.py,resources.py,service.py}`
- `backend/app/agent/runtime/{core.py,run_manager.py,tool_results.py}`
- `backend/app/agent/subagents/{executor.py,checkpoints.py}`
- `backend/app/agent/memory/{backends.py,context.py,history.py,serialization.py,updates.py,middleware.py}`
- `backend/app/{models/orm.py,models/memory_updates.py,repositories/conversation.py,repositories/memory_updates.py}`
- `backend/app/{api/threads.py,api/runs.py,api/memory.py,schemas.py,db.py,main.py,services/workers.py}`
- `backend/app/workspaces/service.py`、`backend/app/agent/middleware/workspace.py`
- `backend/alembic/versions/{0001_initial.py,0008_conversation_memory.py,0009_memory_updates.py}`
- `backend/app/maintenance/phase20_cutover.py`
- `backend/tests/test_phase20_{history,queue,runtime,memory,cutover,postgres}.py`
- `web/app/{agent/page.tsx,draft/page.tsx}`、`web/components/{WorkspacePanel.tsx,WorkNotesPanel.tsx,AppShell.tsx}`
- `web/lib/{api.ts,types.ts}`、`web/e2e/phase20.spec.ts`
- `deploy/compose.phase20-acceptance.yml`、`README.md`、计划和项目规范

## 验证结果

使用独立临时 Python 环境，安装并核对固定 `deepagents==0.7.23`，没有更改用户全局依赖或 .env。

```powershell
# 在 backend 目录，使用上述隔离环境 Python
python -m pytest tests/test_phase20_runtime.py tests/test_phase20_memory.py tests/test_phase20_history.py tests/test_phase20_queue.py tests/test_phase20_cutover.py tests/test_agent_runtime.py tests/test_phase17_runtime.py tests/test_memory.py tests/test_governance.py -q
```

结果：**86 passed**。使用实际 LangGraph/DeepAgents API、InMemory Checkpoint/Store、脚本模型和定向故障注入；不是 PostgreSQL、真实模型或沙箱验收。

前端 `npx tsc --noEmit`、`npm run build` 通过。

```powershell
# 在 web 目录；使用本机 Edge，无需下载额外浏览器
$env:PHASE20_BROWSER_CHANNEL='msedge'
npm run test:e2e -- e2e/phase20.spec.ts
```

结果：**6 passed**，浏览器真实运行，API 使用模拟响应。覆盖固定项目与幂等重试、排队分离、脏笔记/409、仅重试笔记、固定历史分页/恢复身份、正文保存编辑锁。

只读兼容门槛通过；两轮审查发现的恢复重放、完成结果交付、终止释放顺序、恢复分页与竞态、连接池、正文编辑及笔记来源/约束丢失问题均做了定向修复。没有开启第三轮自动审查循环。

## 真实验收入口与未执行事项

`test_phase20_postgres.py` 提供 7 个隔离 PostgreSQL 16 验收场景，目前 **7 skipped**，不能记为通过。测试只接受本地 phase20/test 数据库 URL，每个测试只清理其自身随机 schema。

```powershell
docker compose -f deploy/compose.phase20-acceptance.yml up -d --wait
Set-Location backend
$env:PHASE20_POSTGRES_TEST_URL='postgresql+asyncpg://phase20_test:phase20_test@127.0.0.1:15432/phase20_test'
python -m pytest tests/test_phase20_postgres.py -q -rs
```

当前 Windows 的 5432、6379、8001 服务不可达，Docker Linux 引擎管道不存在；WSL Ubuntu 启动报 `HCS/ERROR_NO_SYSTEM_RESOURCES`。没有反复重试或擅自修改系统资源设置。

尚未执行：真实空库/现有库迁移、旧会话 dry-run/apply、Postgres Checkpoint/Store 集成、真实多进程锁与断电/进程终止故障演练、Redis Worker/SSE 集成、真实模型/MCP/沙箱恢复及完整写作链路验收。

维护切换必须先取得实际停机/沙箱隔离证明；脚本入口如下，证明格式详见模块说明。清单不包含原始对话，也不备份、重新导入旧对话。

```powershell
python -m app.maintenance.phase20_cutover --dry-run legacy.json --maintenance-proof proof.json
python -m app.maintenance.phase20_cutover --apply legacy.json --maintenance-proof proof.json
```

## 与计划的差异及限制

- DeepAgents 0.7.23 强制保留 `read_file` 脚手架；读取器通过 harness 排除该工具，禁用默认子 Agent 和摘要中间件，模型不可执行。自定义 Runtime 节点并非 DeepAgents 天然同构，使用原生 channel 证据补齐。
- 动态委派采用固定 namespace 的 saver 视图，实际底层仍是父图的持久 saver；不是把完整主图迁移至 create_deep_agent。业务恢复始终使用完整 Runtime。
- 子图读取深度最多 8 层，超限明确报错。当前 Checkpoint 的 pending writes 改变时，分页明确要求重新加载，不静默跳项。
- 模型预算使用保守字符估算，不能宣称是供应商 tokenizer 的精确 token 计数；无持久引用的超大必要工具结果明确报错。
- 研究信息更新保留未被人工撤销的历史约束；用户可通过工作笔记编辑修正或删除过期计划，模型不会静默撤销旧事实。来源不足或模型不可用时保留待同步任务。
- 存储、交付、项目笔记和总览使用幂等对账，不宣称跨资源原子提交。
- 本轮没有修改原有 `docker-compose.yml` 的用户改动或 `uploads/`。阶段 18、19 的状态、真实验收结论和学校模板验收要求不变。

## 规范修改

AGENTS.md 新增阶段 20 进行中记录及会话/笔记持久化边界，原因是用户已启动该阶段且实现正式接入。后续 Agent 应使用稳定会话 Checkpoint、固定项目、持久队列和独立笔记更新机制；不得以离线测试替代真实验收或提前登记完成。
