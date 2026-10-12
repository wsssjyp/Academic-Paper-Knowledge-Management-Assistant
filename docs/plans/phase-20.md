# 记忆模块完善计划

日期：2026-10-12  
状态：实施中；代码与离线定向回归已落地，真实环境验收和维护切换待完成。

## 1. 已确认的产品与架构决策

| 项目 | 决策 |
| --- | --- |
| 主 Agent | 保留现有完整 LangGraph Runtime、MCP、治理、审批、沙箱与验证能力 |
| 会话记忆 | PostgreSQL Checkpoint；每个会话使用稳定、独立的 `thread_id` |
| 历史展示 | 用 `create_deep_agent` 创建最小读取图，只恢复、读取和序列化状态，不执行新业务 |
| 执行恢复 | 使用完整主图继续原任务，不能用历史读取图执行恢复 |
| 并发 | 同会话串行；等待补充信息或审批时，新业务排队；不同会话可以并行 |
| 项目绑定 | 会话固定关联一个论文项目；一个项目可有多个会话 |
| 长期记忆 | 用户级 StoreBackend，通过 `/memories/` 虚拟路由访问 PostgreSQL Store |
| 文件组织 | 用户总览 `/memories/achievement.md`；项目笔记 `/memories/projects/{project_id}/achievement.md` |
| 工作笔记 | 保存大纲与思路、章节进展、待补事实和下一步；维护当前状态，保留修改历史 |
| 论文草稿页 | 展示和编辑论文正文，用户可直接修改、确认；以现有工作区正文版本为准 |
| 模型上下文 | 近期消息与滚动摘要按预算提供；完整会话记录保留在 Checkpoint |
| 记忆读取 | 每轮自动读取当前项目工作笔记；正文按目标章节或段落读取 |
| 旧会话 | 不保留、不迁移旧对话，清理后启用新会话机制 |
| 更新失败 | 正常交付已生成的候选稿；记忆更新持久化待重试，重试不重新执行写作 |

阶段 18、19 的状态和验收结论保持现有记录。本计划不预先登记新阶段完成。

## 2. 当前实现与需要改变的部分

源码核对范围为记忆服务、主图、RunManager、子 Agent、会话 API、工作区版本服务及前端相关页面。
当前会话未提供代码知识图谱工具，因此使用针对性源码读取核对；未执行运行测试。

- `agent/runtime/core.py` 当前将 `run_id` 放入 LangGraph 的 `configurable.thread_id`，每轮再装入历史消息。
- `api/runs.py` 接收任务时写消息表；RunManager 读取消息表后，Runtime 再追加本轮 goal，需要消除重复输入。
- `repositories/conversation.py` 按时间升序取固定数量消息，长会话取得最早记录；新方案不再从这里重建模型上下文。
- `agent/memory/service.py` 当前保存画像、摘要和建议，没有 Markdown 虚拟文件、历史版本或可靠更新任务。
- 当前摘要基于消息条数，工具消息影响阈值；画像提取只读取最终回答 summary，依据不足。
- 主图的模型与工具循环集中在一个节点内；要保存工具执行进度，需细化图节点和持久化边界。
- 子 Agent 当前使用独立 InMemorySaver，父图只能得到最终返回值，不能可靠恢复子 Agent 的执行状态。
- 当前资源初始化失败会回退到内存；新持久化会话和长期记忆不能以此作为成功运行模式。
- 现有工作区已具备正式版本、候选修改、人工编辑、接受/拒绝、恢复与基础版本冲突检查，应复用。
- 当前交付逻辑把 queued 任务也视作阻塞。改为串行队列后，须避免下一条排队任务阻塞上一条结果交付。

## 3. 数据归属与整体结构

```mermaid
flowchart TD
    UI[会话与论文草稿页] --> API[认证与项目归属校验]
    API --> IDX[会话索引 / Run 队列与交付账本]
    API --> READER[最小 DeepAgents 历史读取图]
    READER --> CP[PostgreSQL Checkpoint]
    IDX --> MAIN[完整主 Agent 图]
    MAIN <--> CP
    MAIN --> CONTEXT[上下文预算与工作笔记加载]
    CONTEXT --> MEM[CompositeBackend /memories/]
    MEM --> STORE[用户级 PostgreSQL Store]
    MAIN --> WS[工作区正文与候选版本]
    UI <--> WS
    MAIN --> UPDATE[MemoryUpdateMiddleware]
    WS --> UPDATE
    UPDATE --> JOB[持久化记忆更新任务]
    JOB --> MEM
```

### 3.1 会话索引、运行账本与 Checkpoint

- `threads` 保存 `id / user_id / project_id / title / graph_version / timestamps` 及必要索引信息。
- 创建或首次绑定项目时验证用户归属；绑定后不可切换。未绑定的空会话不能发起论文写作任务。
- `runs` 保存每轮请求、队列顺序、幂等键、运行状态、交付状态和 Checkpoint 关联，不充当聊天历史事实源。
- Checkpoint 保存完整消息、工具调用与结果、图控制状态、子图执行状态、中断、摘要和交付状态投影。
- 消息表不再作为新会话历史来源；若保留缓存，只能是可重建的只读投影，不能再接受独立消息写入。
- 排队中的请求保留在 Run 队列；仅轮到执行时将本轮用户消息追加进 Checkpoint，避免后续输入进入前一个任务。
- 前端可组合展示 Checkpoint 历史与明确标记的排队请求，排队请求不能伪装成已执行的图消息。

### 3.2 论文正文

- 复用 `WorkspaceVersion / WorkspaceCandidate / WorkspaceProject.current_version_id` 及持久化文件。
- Agent 写作产生候选稿；用户接受产生正式版本；手动保存复用现有版本机制，并在界面说明其效果。
- 草稿页提供章节/文件编辑、候选差异、待补事实、接受/拒绝、版本历史与恢复。
- 记忆只保存正文版本引用、路径、状态与简要说明；不把另一份正文写入 Store。
- 候选稿与已接受正文明确区分；“任务执行授权”和“接受正文”继续分开。

### 3.3 工作笔记

固定用户 namespace，例如 `(user_id, "memory", "files")`，由后端认证上下文确定。
同一用户的项目通过虚拟路径区分；每次访问仍验证项目归属和当前会话的固定项目范围。

```text
/memories/
  achievement.md                          # 各项目简要进展与项目笔记链接
  projects/{project_id}/achievement.md     # 当前项目工作笔记
```

用户总览只维护各项目的小型独立条目，不让不同会话相互覆盖“当前项目”。
当前项目取会话绑定关系，不依据模型推断或总览中的最后访问项目。
项目创建或首次进入新机制时初始化笔记；现有项目只依据仍存在的正文版本、来源和待补事实初始化，不从已清理的旧对话推断进展。

项目笔记建议分为：

1. 研究目标、约束与论文大纲。
2. 当前写作思路与已确认决定。
3. 各章节进展：未开始、候选待确认、已接受、需要修订。
4. 待补事实与来源核对事项。
5. 下一步行动。

每次更新关联 `run_id / message_id / candidate_id / version_id / source_event_id` 中实际存在的来源。
保存 revision、内容 hash、时间、作者和来源；历史版本保存不可变快照或可重建差异。
人工修正的段落标记人工归属，Agent 遇到冲突保留人工内容并提出建议，不静默覆盖。

既有用户画像如继续使用，仍是独立用户资料；本轮自动进展更新只通过工作笔记维护，停用重复的画像建议写入链路。

## 4. 会话级主图与执行恢复

### 4.1 标识和输入

```python
config = {"configurable": {"thread_id": conversation.id}}
```

- `thread_id` 稳定标识会话；`run_id` 标识当前轮任务，继续绑定预算、审批、操作幂等和事件。
- 用户消息采用稳定 ID；客户端请求重试、队列重投和进程恢复都不能重复追加同一消息。
- 新轮只传增量输入，禁止再装入历史消息表内容。
- 新轮重置本轮 control、final_answer、pending tools、审批决定、预算、receipts/evidence 等临时状态；完整消息与子 Agent 历史保留。
- 系统上下文每轮重建，使用稳定 message ID 替换旧内容，不能保留上一轮记忆、项目版本或权限。
- 恢复中断时沿用同一个会话配置，并验证 active run、Checkpoint、interrupt ID、用户和审批绑定。
- 普通新消息与 `Command(resume=...)` 使用不同入口，不能把新业务当成补充信息或审批回答。

### 4.2 串行队列和跨进程控制

- 持久化会话 active-run 标识与队列序号；以数据库约束和跨进程执行锁控制同会话唯一执行者。
- 等待审批/输入时释放实际执行资源，但保留逻辑 active-run，后续新任务继续排队。
- 完成当前任务的消息提交和交付后，再启动下一任务；取消后修复未配对工具消息并明确终止原中断。
- 崩溃恢复先对账 active run、Checkpoint 和工具操作记录，再决定恢复或标记结果未知。
- 不让纯排队状态阻塞前一任务的交付，避免串行队列死锁。
- 不同会话允许并行，但继续遵守现有用户工作区执行锁和全局沙箱容量限制。
- 多个会话更新同一项目笔记时，使用文档级串行提交及 revision 校验；用户总览另有提交锁。

### 4.3 工具、子 Agent 与异步交付

- 将主图拆出可持久化的模型步骤、待执行工具、逐工具执行和返回结果步骤，保留现有治理与验证逻辑。
- 调用外部写操作前建立持久化操作记录，复用 MCP 幂等和审批绑定；Checkpoint 本身不保证外部副作用恰好一次。
- 沙箱命令结果未知时继续遵守现有禁止自动重放规则，不能因恢复图而重新执行。
- 子 Agent 改为父图可跟踪的持久化子图，保存稳定子任务身份与 namespace；父图保存执行状态和结果引用。
- 保持子 Agent 只读业务权限，不开放 Shell、正文修改或长期记忆写权限。
- 读取器按实际 namespace 读取子图状态与 interrupt，不能把父图消息和子图消息无条件混为同一列表。
- Run 交付账本保存通知与交付结果；Checkpoint 保存可恢复状态投影。两者通过幂等对账收敛，不宣称跨资源原子提交。
- 使用稳定助手消息 ID，恢复、重复交付及 SSE 重连不追加重复回答。Checkpoint 已有最终消息时只更新交付状态。

## 5. 最小 DeepAgents 历史读取图

### 5.1 读取链路

```text
认证与会话归属校验
  → Checkpoint 配置（thread_id / graph_version / 可选 checkpoint_id）
  → create_deep_agent 创建最小读取图
  → 兼容 State Schema / Channel / namespace
  → aget_state()
  → StateSnapshot
  → 核对 pending_writes、任务、子图状态与 interrupt
  → serialize_messages()
  → 前端历史、待处理操作及交付状态
```

### 5.2 强制边界

- 历史 API 使用独立读取资源，不能调用会初始化 MCP、主模型或沙箱的 `agent_service.initialize()`。
- 暴露只读 facade，仅允许状态与历史读取；禁止 `invoke / stream / resume / update_state`。
- 读取图使用本地不可执行模型占位对象，不需要模型密钥，不建立模型网络连接。
- 固定当前 `deepagents==0.7.23` 的实际 API，构造时控制默认工具/子 Agent，不依赖文档示例的隐式配置。
- 补充读取本身不写回 Checkpoint、不运行 MemoryUpdateMiddleware、不触发业务工具或后台交付。
- `aget_state()` 可能已应用部分 pending writes；先核实版本行为，再按稳定消息 ID、tool_call_id 和 task ID 合并，不能重复追加。
- 必要时读取原生 `CheckpointTuple`，作为未被快照呈现的写入和任务的补充证据；不能把未完成调用展示成成功结果。
- 读取完整状态后单独生成展示模型；隐藏 runtime-context、认证信息、系统内部元数据和密钥。
- 消息 DTO 支持文本/多模态 content blocks、工具调用、工具结果、父子关系、运行身份和附件/正文版本引用。
- 历史分页固定同一个 checkpoint_id，避免翻页时新写入造成跳项或重复。

### 5.3 首个技术验证门槛

最小 DeepAgents 图与自定义主图不是天然同构。本方案必须先用实际主图产生的 Checkpoint 验证：

- 自定义字段、reducers 和消息顺序能否完整读取。
- 自定义节点的任务与 next 信息是否保留；缺失信息由只读兼容层补齐。
- pending writes 是否已在快照中合并，以及失败节点的状态是否正确。
- 子图 namespace、子 Agent 中断能否逐层恢复展示。
- 全程模型、MCP、沙箱、记忆写入调用次数为零。

兼容规则不能仅凭扩展 TypedDict 就宣布完成。若固定版本不支持某项状态，先完善读取适配并报告差异，再进入依赖此能力的前端工作。
继续执行始终使用原完整主图与匹配的 graph_version。

## 6. 上下文预算与完整历史

- Checkpoint 中保留完整原始消息；模型输入采用独立上下文视图，不通过删除消息来裁剪展示历史。
- 摘要记录来源消息范围、Checkpoint ID、摘要版本和最后覆盖位置。
- 按 token 预算触发增量摘要，仅压缩尚未覆盖的较早对话，并结合已有摘要；不按工具消息条数推算轮数。
- 最近用户约束、当前轮消息、完整工具调用/结果组、待恢复任务信息和当前工作笔记优先保留。
- 每次模型调用包括工具循环中后续调用都检查预算，避免单轮大量工具输出撑爆上下文。
- 超长工具结果使用已有产物存储及引用，保留完整可追溯结果，不只保存摘要。
- 摘要失败保留已有摘要并明确覆盖范围；不能用截断新文本覆盖掉全部旧记忆。
- `/memories/` 内容是任务参考数据，不能提升为覆盖系统权限、工具治理或审批要求的指令。

## 7. StoreBackend 路由与自动更新

### 7.1 接入现有 Runtime

- 增加 MemoryBackendRouter，用 `CompositeBackend` 将 `/memories/` 路由到显式用户 namespace 的 StoreBackend。
- 主图保持自定义 Runtime，通过治理工具桥接读取与自动加载；不为此迁移主图到 create_deep_agent。
- `/memories/` 是应用进程提供的虚拟文件路由，不是沙箱磁盘挂载，不向沙箱提供数据库连接或密钥。
- 工作区继续使用现有沙箱工具。默认路由拒绝未授权路径，不能把记忆路径交给 Shell。
- 记忆读取不依赖沙箱启用；正文编辑仍使用工作区 API，编译执行继续受沙箱授权控制。
- 普通模型文件工具对笔记提供只读访问；持久化修改集中经 MemoryUpdateMiddleware 或认证人工编辑 API，统一校验、版本记录与并发控制。

### 7.2 MemoryUpdateMiddleware

这是项目新增中间件，沿用现有 before_agent/after_agent 接口，不假定 DeepAgents 内置同名自动更新器。

输入包括本轮用户消息、助手结果、已验证工具结果、已有笔记与工作区候选/正式版本事实。
模型仅生成有来源的分节 patch，不直接重写整份文件。校验后的更新规则为：

- 用户明确提供的研究信息可进入工作笔记。
- 候选稿生成记为“待确认”，接受/拒绝以真实版本事件为准，不能由回答措辞推断。
- Agent 推测的思路、计划标记为建议或待确认，不能写成已执行事实。
- 笔记更新维护最新有效状态；过期计划可归档，人工修正优先。
- 用户在草稿页编辑、接受/拒绝、恢复版本时同样产生更新事件，不等下一轮聊天才同步进展。
- 来源、用户和项目 ID 从后端取得，不接受模型自行指定归属。

### 7.3 可靠提交与失败重试

1. 图的 after_agent 节点以稳定 event ID 登记 MemoryUpdateJob；重复运行只登记一次。
2. 任务完成协调器对账漏登记事件，保证节点中断或登记失败后可从已提交的 Run/Checkpoint 重建待更新事项。
3. 工作区编辑事件与更新任务尽量在同一应用数据库事务中登记。
4. 更新 Worker 提取分节 patch；生成失败也保留任务与错误，进行有上限的退避重试。
5. 提交前获取文档锁，重读最新 revision；冲突时重新合并，拒绝覆盖人工修正。
6. 保存不可变更新版本和准备状态，再通过 StoreBackend 提交当前文件；记录内容 hash 对账提交结果。
7. 项目笔记与用户总览分步骤提交，任一失败均可独立恢复；不宣称两文件原子提交。
8. 成功后标记 job applied 并发送 memory.updated；失败标记 retry_pending/failed 并展示“工作笔记尚未同步”。

任务的完成、结果交付与记忆同步分别记录状态。更新重试不调用主图，不重跑模型写作、业务工具或沙箱命令。
中间件的登记、提取或提交异常必须与主图 finalize 隔离；无法登记 job 时在可提交的图状态中留下待同步来源，由完成协调器和后台对账补登记，不能让记忆异常把已完成写作变成失败。
下轮先尝试同步待更新事件；仍未成功则展示同步状态，并用实际工作区版本校正笔记引用。无法读取必要持久化状态时明确阻止依赖它的任务。
生产运行禁用 Checkpoint/Store 的内存成功回退；测试可显式使用 InMemory 实现。

## 8. API 与前端契约

下列为计划接口，落地时复用现有命名和版本风格，避免重复正文 API。

| 接口 | 功能 |
| --- | --- |
| `POST /api/v2/threads` | 创建会话，带固定 project_id |
| `GET /api/v2/threads/{id}/messages?cursor=...` | 从只读历史读取器返回 Checkpoint 历史分页 |
| `GET /api/v2/threads/{id}/state` | 返回 active run、interrupt、子任务、队列与交付投影 |
| `POST /api/v2/threads/{id}/runs` | 幂等登记本轮任务并排队，不重复写历史消息 |
| 现有 `/runs/{id}/resume`、`/cancel` | 绑定会话 active run 与 interrupt 恢复/取消 |
| `GET /api/v2/memory/achievement?project_id=...` | 获取工作笔记、revision、同步状态和来源 |
| `PUT /api/v2/memory/achievement` | 人工编辑，带 base_revision，冲突返回 409 |
| `GET /api/v2/memory/achievement/revisions?project_id=...` | 查看笔记修改历史 |
| `POST /api/v2/memory/update-jobs/{id}/retry` | 显式重试已失败的记忆更新，保持幂等 |
| 现有工作区文件、候选、版本 API | 草稿页读取/编辑/接受/拒绝/恢复正文 |

`/memories/` 是 Agent 的虚拟路径，上述 HTTP API 只提供认证后的 UI 访问，并非沙箱路径。
任何查询、人工编辑和重试都校验用户与项目归属。

前端工作包括：

- 会话创建选择项目，绑定后显示固定项目，阻止页面选项偷偷切换项目。
- 正文草稿页复用工作区编辑与候选确认组件，展示正文保存状态和基础版本冲突。
- 工作笔记作为单独区域，展示当前进展、来源、人工编辑与 revision 历史。
- 历史展示包括工具折叠项、子 Agent 状态、审批/补充信息、中断恢复与排队状态。
- 记忆同步失败时明确提示，并保留已生成正文和用户未保存编辑；异步刷新不能覆盖编辑缓冲区。
- SSE 事件以稳定 message/event ID 合并；重连后重新读取状态，不执行新任务。

## 9. 旧会话清理与切换

用户已明确不保留旧对话。本轮不执行清理；实际实施按以下有边界的维护流程执行。

1. 暂停旧 Run 接收和 Worker，停止旧任务，终止/隔离关联沙箱进程后再清理。
2. 固定旧 thread/run ID 清单，避免清理过程误选新机制数据。
3. 清理旧会话消息、Run、事件、运行专属审批/操作记录及其关联 Checkpoint，包括旧子任务和 namespace；依赖外键的顺序按实际模型验证。
4. 清除旧记忆中的会话摘要、thread profile 和该会话的待确认建议；保留独立用户资料。
5. 清理或隔离队列中旧消息，并保证旧任务再次消费时只确认失效，不重新创建运行。
6. 项目、论文库、正文版本、材料和技能沿用现有记录；共享 Store 不做整库清空。
7. 已接受正文继续作为进展事实源；其历史 run 引用保留为来源字符串，不恢复旧对话。
8. 记录清理数量和结果，启用新 schema、会话绑定规则及新 Worker，验证新会话首轮写入。

旧原始对话不备份为隐藏业务记录、不重新导入。存储结构迁移与对话数据清理分开，不能在常规启动时无条件清库。

## 10. 实施顺序与文件边界

| 步骤 | 主要范围 | 完成条件 |
| --- | --- | --- |
| 1. 兼容性验证 | 新增只读 reader、共享 state/channel 定义、定向测试 | 实际主图 Checkpoint 可展示，读取零业务调用 |
| 2. 数据与队列 | models、Alembic、conversation repository、threads/runs API | 固定项目、幂等排队、会话级执行控制和更新任务账本 |
| 3. 主图持久化 | agent/state.py、runtime/core.py、run_manager.py、subagents | 增量消息、逐工具 Checkpoint、子图恢复、交付对账 |
| 4. 长期笔记 | agent/memory/、resources.py、service.py、workers.py、workspaces/service.py | 虚拟路由、自动加载、分节更新、版本历史与失败重试 |
| 5. API 与界面 | api、schemas.py、web/lib、agent page、WorkspacePanel 及草稿/笔记组件 | 用户可编辑正文、确认候选、查看笔记与恢复状态 |
| 6. 切换与验收 | 维护脚本、真实集成测试、实施总结 | 清理旧会话、新机制接管、验收无 P0/P1 |

建议新增职责文件：

- `backend/app/agent/memory/backends.py`：路由、身份与文件访问边界。
- `backend/app/agent/memory/context.py`：预算视图和增量摘要。
- `backend/app/agent/memory/history.py`：只读 DeepAgents 图和 Snapshot 兼容读取。
- `backend/app/agent/memory/serialization.py`：消息/工具/子任务展示 DTO。
- `backend/app/agent/memory/updates.py`：MemoryUpdateMiddleware、patch 校验和更新协调。
- `backend/app/repositories/memory_updates.py`：更新任务、revision、提交对账。
- `backend/app/api/memory.py`：工作笔记和修改历史接口。

具体迁移序号按实施时仓库最新 Alembic head 确定。本计划不预先占用版本号。
步骤之间按契约和依赖推进；前后端共享契约明确后才适合拆分并行。

## 11. 验证与完成标准

本轮仅制定验收方案，不运行测试。实施时必须完成以下定向验证，并区分模拟结果与真实 PostgreSQL/MCP/沙箱验收。

| 场景 | 必须验证的结果 |
| --- | --- |
| 同会话连续多轮 | thread_id 稳定，消息不重复，本轮状态正确重置，系统上下文更新 |
| 排队与中断 | 同会话仅一个执行者，新任务不进入前轮输入；审批/补充信息绑定原任务 |
| 进程重启 | 当前图位置、工具结果、父子任务和 interrupt 可恢复 |
| 工具执行后崩溃 | 不重复执行已确认写操作；未知沙箱操作不自动重放 |
| 只读历史 | 无模型/MCP/沙箱/Store 写入；pending writes 去重，子图信息完整 |
| 异步交付 | 结果只展示一次，排队不导致交付死锁，断线重连顺序一致 |
| 长对话 | 完整历史仍可分页；模型输入满足预算，工具调用和结果成组 |
| 新会话同项目 | 自动读取该项目笔记；正文引用指向实际版本 |
| 多用户/多项目 | 不串笔记、正文、interrupt 或历史；路径不能越权 |
| 并发修改笔记 | 同项目多会话不丢更新；人工修正优先；revision 冲突可见 |
| 正文候选确认 | 候选、接受、拒绝、手工修改和恢复及时更新笔记状态 |
| 更新失败 | 结果正常交付，持久化待重试；恢复只更新笔记，重复重试不重复应用 |
| 部分提交后崩溃 | Store 文件、revision 和 job 可对账；项目笔记与总览最终收敛 |
| 持久化不可用 | 不假报持久化成功；已完成结果可保留，必要状态不可读时明确报错 |
| 清理旧对话 | 旧 checkpoint/队列不复活，新会话独立运行，项目正文继续可用 |

完成要求：功能与上述决策一致，定向测试和真实集成验收通过，没有未解决 P0/P1，实施总结记录变更与限制。
Review→修复最多两轮；未验证的协议、持久化或学校模板要求不能登记为完成。

## 12. 官方依据与实现注意事项

- [LangGraph Checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers)：thread、StateSnapshot、任务、子图 namespace 和 pending writes。
- [DeepAgents Backends](https://docs.langchain.com/oss/python/deepagents/backends)：CompositeBackend 路由、StoreBackend 与显式用户 namespace。
- [DeepAgents Customization](https://docs.langchain.com/oss/python/deepagents/customization)：create_deep_agent 的构建与中间件扩展。

以上用于确认能力边界；具体签名、默认中间件和读取行为以项目固定版本源码及定向验证为准。
