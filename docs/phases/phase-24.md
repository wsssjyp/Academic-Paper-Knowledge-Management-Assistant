# Phase 24 实施记录

日期：2026-10-17

状态：进行中。代码与离线验证交付；后续用户授权隔离真实验收，部分通过但整体未通过。未迁移原应用或切换目录。阶段 18–23 的状态和验收结论保持不变。

真实验收记录：`docs/testing/phase24-acceptance-2026-10-17.md`。应用确定性编译存在缺少持久授权记录的 P1，禁止登记完成或启用普通部署。

## 实施内容

- 新增用户唯一 `user_sandboxes` 绑定及 `agent_subtasks` 持久队列，迁移顺序为 `0012_phase23_drafts → 0013_phase24_sandbox → 0014_phase24_subtasks`。
- `SANDBOX_USER_ENABLED=false` 默认关闭。保留旧沙箱入口；显式打开新开关后采用用户级管理器、稳定挂载、每次调用的精确读写范围及 generation fencing。
- 用户公共目录、项目和任务文件持久化。当前任务只获得授权输入、固定正文/草稿、固定技能/指令及自身输出范围；子任务只能写独立输出，记忆只读。
- PostgreSQL advisory lock 协调全局容量、用户任务组和命令。实例最多两个，单实例 1 CPU / 1 GiB；活跃每 60 秒续约到 660 秒，空闲 900 秒回收；状态轮询不续约。
- 任务结束清理前后台进程，无法确认则销毁/隔离；未知创建、销毁和命令结果不自动重放，保留容量和操作记录。只有已知无副作用读取最多重试一次。
- 统一文件工具以沙箱代理为默认路由；`/memories/` 留在 PostgreSQL Store，不挂载进容器。主 Agent 写记忆复用 prepared/committed 修订事务与基础 revision，保护人工段落。
- manifest 采用 SHA-256 对象缓存、不可变完整版本与原子发布指针，任务固定技能及项目指令版本；删除只影响新受管理版本，不删除用户普通文件。
- 异步委派立即返回任务 ID，父 Run/tool-call ID 幂等，独立 checkpoint namespace，最多两个子任务；查询、等待、取消、租约 fencing、父结果审阅和取消传播接入现有 Runtime，规则集中在 `agent/state/definitions.py`。
- 新增用户级 `/api/v2/sandbox`、共享文件 CAS 管理、项目指令编辑/预览/显式发布、子任务状态；旧项目入口转接用户级管理。`/chat`、`/draft` 异步预热，页面保持可用。
- 新增只复制的文件迁移工具，支持预检、哈希校验、重入恢复和冲突中止；源文件保留，不自动修改配置或切换存储。

## 主要修改文件

- 生命周期：`backend/app/agent/sandbox/{manager,persistent,backend}.py`、`models/sandbox.py`、`config.py`、`main.py`。
- 子任务：`backend/app/agent/subagents/{durable,executor,checkpoints}.py`、`agent/runtime/{core,run_manager}.py`、`agent/state/definitions.py`、`models/subtask.py`、`services/workers.py`。
- 文件与指令：`backend/app/agent/memory/{files,updates}.py`、`workspaces/{shared,instructions,manifest,service,compilation}.py`、`agent/middleware/workspace.py`、`agent/tools/workspace_request.py`。
- API/UI：`backend/app/api/{sandbox,workspace_execution}.py`、`web/components/{SandboxPanel,ResearchChat,DraftWorkbench,ResearchTimeline}.tsx`、`web/lib/api.ts`。
- 迁移与回归：两条 Alembic 迁移、`backend/app/workspaces/migrate_user_storage.py`、`backend/tests/test_phase24_*.py`、`web/e2e/phase24.spec.ts`。

## 离线验证

全部使用 SDK 替身、隔离测试存储、模拟模型或浏览器 API 拦截，不代表真实生命周期、数据库锁或内核隔离验收。

- 后端整合定向回归：186 passed、1 skipped（Windows 无创建符号链接权限），覆盖 Phase 24、既有沙箱、记忆、Runtime、集中状态定义、写作编译和 MCP 边界。
- 浏览器 Phase 24：3 passed；TypeScript 类型检查通过。
- Alembic 两条增量迁移离线 SQL 生成通过，未连接数据库。
- 生命周期专项及旧沙箱/编译回归：65 passed；异步子任务、历史 Runtime/主图/MCP 边界回归：86 passed（与整合回归存在重叠，不相加）。

## 后续切换流程（本轮不执行）

1. 停止入队并排空主任务、子任务及命令。明确取消无法结束的旧任务，未知结果先协调；不得自动续跑旧任务。
2. 备份 PostgreSQL、LangGraph checkpoint/store、项目文件和用户文件，保存文件哈希清单并核对备份可读。
3. 在维护窗口执行数据库增量迁移。文件复制先预检，确认源目标布局后再显式 `--apply`；工具不会删除源或覆盖不同哈希目标。
4. 保留原项目 ID、正文/草稿/候选、材料、技能、笔记和 checkpoint。此实现沿用 `agent-state-v1`，无需清空或转换现有历史。
5. 使用隔离测试用户完成真实验收后才打开新开关。旧会话可以提交新目标；回滚先停止入队，保留新文件和数据库记录后关闭新开关，不直接重放未决命令。

文件复制命令（在 `backend` 目录运行）：

```powershell
python -m app.workspaces.migrate_user_storage <source-directory> <separate-target-directory>
python -m app.workspaces.migrate_user_storage <source-directory> <separate-target-directory> --apply
```

工具保留输入相对布局；不会猜测用户/项目归属或自动转换配置。稳定用户挂载可以继续引用既有项目目录，迁移前必须明确目标布局。

## 首轮交付时未验收项（历史记录）

首轮交付时，真实 PostgreSQL 16 多进程容量/租约竞争、服务重启恢复、SDK 生命周期与稳定挂载、Shell 跨项目/符号链接隔离、后台进程清理及 1 GiB 中文 LaTeX 编译均未执行。后续用户授权验收的实际结果、修复和未解决项以新增真实验收记录为准，不能据单项通过登记阶段完成。

当前会话无 codebase-memory MCP 工具，代码发现使用定向源码回退，未声称知识图谱覆盖完整。

## 后续完善：移除手动编译入口与预热解耦（2026-10-17）

用户要求完善沙箱，并允许暂时移除 P1 对应的编译按钮。本轮不修改阶段完成状态。

- 写作工作台移除“编译 PDF”按钮和创建编译 Run 的前端代码；保留历史 PDF、下载、日志和已有任务取消。空预览不再引导点击已移除按钮。后端编译授权缺陷仍未修复，不能据入口移除宣称 P1 技术问题已解决。
- 草稿已有修订通过不可变快照直接读取；首次初始化仅锁定项目行并再次检查草稿头，不等待沙箱持有的用户执行锁。保存、合并、接受等写操作仍使用原有执行锁。
- 共享工作区增加“准备环境”，允许回收后显式准备；协调仍保留未决操作时返回 unknown 并展示待管理员核对提示，不再显示为协调成功，不自动清除预留或重放命令。
- 应用 Sandbox overlay 显式透传 `SANDBOX_USER_ENABLED`，默认仍关闭。启动控制服务与切换应用目录继续作为不同步骤处理。
- 增加慢预热锁的离线回归、协调结果回归及浏览器检查；另增加隔离 PostgreSQL 的真实锁/并发初始化验收用例，本轮未连接真实数据库执行。

Docker Desktop 端口冲突后的完整恢复仍待真实复验；本轮未创建真实沙箱、执行应用迁移或切换既有目录。

本轮验证：后端定向回归共 55 passed、10 skipped（1 项 Windows 符号链接权限、9 项未配置独立数据库的真实 PostgreSQL 验收）；前端 `tsc --noEmit` 通过，Phase 23/24 浏览器模拟 API 回归 10 passed。离线结果不替代真实预热延迟与恢复验收。
