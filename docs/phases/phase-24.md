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

## 用户授权本地启用（2026-10-17）

用户随后明确要求开启沙箱。本次对当前本地应用启用两个开关，不将该操作提升为阶段完成或整体故障恢复验收通过，也不改变其他部署的默认关闭配置。

- API/Worker 原本均已停止，数据库仅有两个 completed Run。先备份应用 PostgreSQL 并用 `pg_restore --list` 校验，工作区 8 个文件完成复制备份及逐文件 SHA-256 校验。
- 应用迁移从 `0011_phase22_chat` 升级到 `0014_phase24_subtasks`，未执行历史清理或旧会话维护切换。
- 复用原 `paper-assistant_workspaces_storage` 卷，以 Docker daemon 的真实卷路径作为后端、MCP 与控制服务相同的 Linux 绝对路径。旧 `/data/workspaces` 挂载仍保留，不删除、不覆盖或复制切换原有正文；用户沙箱目录新增于同一持久卷。
- 独立普通应用控制服务 `paper-sandbox-sandbox-server-1` 启动，未启用或复用已停止的验收控制服务。Docker Desktop 代理模式启用。
- 应用健康检查返回 200，Postgres/Redis/Qdrant/models/MCP 均为 ok；真实 prepare 返回 warm，再次 prepare 复用原逻辑 ID 和 generation。执行实例实际限制 1 CPU / 1 GiB，原草稿读取 200，原文件哈希复核一致。
- 本机私密配置、数据库/文件备份、启动脚本与冒烟证据位于 `D:/private/paper-sandbox-enable-20261017-212352/`；密钥未写入仓库。后续本机启动使用其中的 `start.ps1`，以保持沙箱 overlay 和专用镜像，不应改用缺少 overlay 的普通启动命令。
- 后端复用已验证依赖镜像并打包当前源码；前端按现有 lockfile 构建生产镜像，大包下载缓慢后改用校验完整性后的 npm 缓存。`localhost:8080/chat`、`/draft`、`/api/v2/health`、`/api/v2/sandbox` 均返回 200；部署后的前端资源包含手动编译暂停文案与准备环境入口。

本次启动不包含真实写作/模型任务、端口冲突后的完整恢复或学校模板验收。手动编译入口仍移除，后端原授权问题仍保留。

## 编译执行证据与最终回答校验修复（2026-10-17）

真实 Run `b0482aef-6fe8-4a4d-b64d-93665576d985` 的编译工具已返回退出码 0 和三个持久产物，但模型将 artifact ID 填入研究 evidence ID，因研究证据集合为空在最终校验时失败。

- 编译结果新增与 Run、用户和项目绑定的执行来源及 `workspace_execution` 证据，ID 使用独立 `workspace-compile:<run>:<artifact>` 命名空间。
- 校验器仅从当前身份匹配的成功编译工具回执重建执行引用，不信任模型填入的产物元数据或孤立 evidence。已核验产物 ID 可规范化为执行证据 ID，最终回答补齐服务器产物元数据。
- 执行引用与论文证据区分；编译产物不能支持 experiments，不能显式伪装为 paper 来源，也不作为后续 Run 的历史研究证据导入。提示词同步明确两类引用。
- 定向回归 49 passed，覆盖编译、最终引用验证、现有研究对话与 Runtime；包含未知/跨 Run/跨用户/跨项目引用拒绝、混合论文与执行证据和历史隔离。
- 已更新本机 backend/MCP 镜像。读取原 Run 的真实工具事件、校验失败事件和三个 Artifact 数据库记录，核对实际文件大小后，仅在内存补建旧记录尚无的来源字段并重放引用结构校验：三个原始 claim 和三个产物引用通过。未调用编译器或模型，未重写原失败 Run、Checkpoint 或事件，也未修改正文。

原失败 Run 保持审计原状，本次修复作用于后续运行；不据结构重放宣称模型语义核验、学校格式或整体故障恢复验收完成。

## 研究对话交互与项目 PDF 保留（2026-10-18）

根据用户截图完善对话平台，阶段继续保持进行中，阶段 18–23 的状态不变。

- 研究过程增加公开行动说明、实际调用参数、执行日志、耗时和产物入口；合并环境准备/就绪事件，继续按 Run 和调用 ID 去重。仅展示模型公开消息与工具事实，不读取 provider reasoning 字段。工具调用前的流式说明归入过程，不再作为未完成回答残留。最终回答提示要求先给结论和交付物，将命令和日志留在过程。
- 补充信息支持最多六个结构化问题，每题一条建议和独立输入；采用建议只填入回答，用户明确提交后才恢复，不充当工作区授权。保留旧 question 中断兼容。
- 工作区授权默认展示目标、范围和共享目录写权限，技术 ID、版本和技能折叠；提交成功隐藏该中断，旧状态轮询不重新打开；失败保留重试，新中断仍正常显示。
- 项目编译查询同时支持确定性编译 Run 和真实 workspace_compile 工具事件；最终回答校验失败不影响已成功生成的 PDF。预览绑定准确的编译回执与产物，不能借用同 Run 其他尝试的 PDF。保持项目/用户隔离，失败后保留上次成功预览。草稿页轮询新产物时保留未保存编辑。
- 新编译 PDF、日志和源码包不再使用临时附件 TTL；新增 `0015_persistent_compile` 为数据库中仍保留的旧编译产物取消过期时间，不重新生成已清理文件，不改写 Run、Checkpoint 或正文。下载保留实际文件名及扩展名。
- 新增前端 Docker context 排除规则，避免本机 node_modules、开发构建缓存和私密环境文件进入 Linux 生产构建。

验证：后端定向回归 32 passed，研究 Runtime 回归 20 passed；独立 `phase21_chat_test_20261018` 数据库、随机 schema 的真实 PostgreSQL 16 编译/保留/隔离验收 7 passed，测试数据库已删除。浏览器模拟 API 共 14 个不同用例通过，覆盖上述交互、历史 Markdown、草稿候选与刷新恢复；另复跑两项用于截图检查。首轮浏览器失败分别为测试 alert 定位歧义与未安装默认 Chromium，已修正定位并改用已有 Edge 通过。TypeScript 检查通过。

本次回归未调用真实模型或新建沙箱，不代表故障恢复、学校模板或完整阶段验收通过。既有手动编译授权缺陷和按钮暂停状态保持不变。

本机应用更新：在确认没有未结束 Run 后，备份应用 PostgreSQL 并用 `pg_restore --list` 核对目录；升级到 `0015_persistent_compile`，现存 3 份 PDF 和 3 份日志的过期时间已清除。保持原沙箱 overlay、持久卷和专用启动脚本，只替换 backend/MCP/web 镜像为 `chat-20261018`。前端 Linux 生产构建和类型检查通过；补齐本机缓存后构建，未修改依赖版本。经 `localhost:8080` 核对 `/chat`、`/draft`、健康接口和新前端资源均为 200；真实项目编译查询识别 `agent_compile`，原有 PDF 73,416 bytes 可下载，文件名为 `thesis-preview.pdf`，草稿读取 200。数据库备份、旧镜像配置和冒烟证据保存在 `D:/private/paper-chat-improvements-20261018/`。未清理会话、Checkpoint、笔记或正文，未重放编译或模型任务。

## 已归档会话删除（2026-10-18）

- 归档会话的“会话管理”提供删除入口和二次确认；取消不请求后端，失败保留当前会话，成功移除列表并重置选中会话及历史请求。
- 新增 `DELETE /api/v2/threads/{thread_id}`，仅所有者可删除已归档且无未结束/未交付任务的会话。不存在或越权返回 404，状态冲突返回 409，成功返回 204。
- 使用现有 metadata 的 `deleted_at` 墓碑实现逻辑删除，无需数据库结构迁移。删除后普通/归档列表和会话历史接口不可访问，不能通过恢复会话重新显示；底层审计、Checkpoint、Run 和产物不做物理清理，项目、笔记、草稿及 PDF 保留，项目编译预览仍可读取真实回执。
- 定向验证：后端 9 passed，独立 PostgreSQL 16 的删除/隐藏/不可恢复/项目与产物保留检查 1 passed；Edge 浏览器模拟 API 1 passed，覆盖确认取消、失败重试、成功移除和刷新。TypeScript 检查通过。首轮 PostgreSQL 用例缺少项目初始版本，补齐 fixture 后通过；首轮 Edge 启动退出，关闭测试 GPU 后通过。

阶段状态及既有验收限制不变，未删除原应用的已有会话。

本机已更新为 `thread-delete-20261018` backend/MCP/web 镜像。生产构建通过，未执行结构迁移；新建临时会话验证未归档删除 409、归档后删除 204、历史读取及恢复 404，归档列表不再包含测试会话。真实项目编译预览保持原回执，73,416 bytes PDF 仍可读取，`/chat`、`/draft` 和健康检查为 200。仅删除本次创建的测试会话，冒烟记录保存在 `D:/private/paper-chat-improvements-20261018/thread-delete-live.json`。
