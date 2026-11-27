# 论文助手 Agent — 项目实施规范

## 1. 项目概述

构建一个 AI/ML 论文知识管理助手：

> 用户上传论文 PDF → 自动解析 → 提取结构化标签 → 写入 Postgres 关系图谱 + Qdrant 稠密/稀疏混合索引 → 用户查询实验方向 → Agent 通过混合检索 + 关系查询生成结构化建议报告。

**AGENTS.md 是项目级事实源，但不负责描述模型内部推理过程。**

---

## 2. 技术栈

| 层 | 选型 |
|---|---|
| 后端 | FastAPI + Python 3.11+ |
| 前端 | Next.js + React 19 + Tailwind CSS + lucide-react |
| 图谱 | Postgres 关系表（papers / directions / methods / paper_relations） |
| 向量库 | Qdrant，dense + BM25 sparse named vectors |
| 会话存储 | Postgres，thread、消息、Run、事件和 LangGraph checkpoint/store |
| Embedding | 阿里云百炼 qwen3.7-text-embedding-flash（OpenAI 兼容接口） |
| LLM | OpenAI 兼容聊天接口，默认 DeepSeek |
| PDF | PyMuPDF (fitz) |
| 配置 | `.env` + Pydantic Settings |
| 测试 | pytest + FastAPI TestClient + Playwright |

---

# 3. Agent 角色

项目定义四种角色：

| 角色 | 默认推理深度 | 职责 | 是否修改代码 |
|---|---|---|---|
| Planner | medium | 分析需求、制定阶段计划 | 否 |
| Backend | medium | 后端实现与测试 | 是 |
| Frontend | medium | 前端实现与测试 | 是 |
| Reviewer | low | Review 代码并报告问题 | 否 |

### Reasoning 原则

1. 默认使用 `medium`。
2. 只有复杂架构、跨模块设计或难以定位的问题才提高 reasoning。
3. Reviewer 默认使用 `low`。
4. 不因为任务简单而进行长时间分析。
5. 不重复分析已经明确的信息。

---

# 4. 主 Agent 行为规范

主 Agent 是当前会话的协调者，按任务依赖和规模选择单 Agent 或多 Agent 协作。
2026-10-12 用户取消默认单 Agent 约束；需要时可以主动唤起子 Agent，仍须遵守任务边界与并行条件。

## 4.1 默认工作模式

对于普通任务：

```text
理解需求
↓
检查相关文件
↓
制定最小修改方案
↓
实施
↓
验证
↓
报告结果
```

不要因为 AGENTS.md 中存在多 Agent 设计，就自动 spawn 子 Agent。

---

## 4.2 什么时候使用子 Agent

只有满足以下任一条件时，才考虑使用子 Agent：

- Backend 与 Frontend 可以真正独立并行；
- 任务规模明显较大；
- 用户明确要求多 Agent 协作；
- 单个 Agent 独立完成任务会明显降低效率。

无需拆分时由主 Agent 直接完成；不存在默认禁止子 Agent 的限制。

---

## 4.3 Spawn 前必须满足

在 spawn 子 Agent 之前，主 Agent 必须明确：

1. 子 Agent 的唯一目标；
2. 允许修改的目录；
3. 禁止修改的目录；
4. 完成条件；
5. 验证方式。

任务必须足够具体，避免：

> “分析整个项目并完成相关工作。”

推荐：

> “仅修改 `backend/app/services/parser.py`，实现 PDF 文本清洗。完成后运行对应 parser 测试，并报告修改文件和测试结果。”

---

# 5. 子 Agent 约束

Backend / Frontend 子 Agent：

- 只能修改任务指定目录；
- 不执行 Git 操作；
- 不修改 `AGENTS.md`；
- 不修改其他 Agent 正在负责的文件；
- 不重复执行已经成功的命令；
- 完成任务后立即停止；
- 必须返回：
  - 修改文件；
  - 完成内容；
  - 测试结果；
  - 遗留问题。

### 子 Agent 禁止行为

禁止：

- 无限搜索；
- 无限读取文件；
- 重复运行相同命令；
- 在没有新信息时继续分析；
- 自行扩大任务范围；
- 自行 spawn 其他 Agent；
- 执行 git commit / merge / rebase；
- 修改项目总体规划。

---

# 6. 多 Agent 协作流程

只有任务确实需要多 Agent 时才使用：

```text
主 Agent
   │
   ├── Planner（必要时）
   │
   ├── Backend ─────┐
   │                │
   └── Frontend ────┤
                    ↓
                 主 Agent
                    ↓
                 Reviewer
                    ↓
             是否存在 P0/P1？
               │       │
              是       否
               │       │
          定向修复       ↓
               │       阶段总结
               ↓
             Reviewer
```

## 6.1 并行条件

Backend / Frontend 只有在以下条件同时满足时才并行：

- API 契约已经明确；
- 两边没有共享文件冲突；
- 一方不依赖另一方尚未完成的接口。

否则：

```text
Backend
  ↓
验证 API
  ↓
Frontend
```

---

# 7. Reviewer 规则

Reviewer 只负责发现问题，不直接修改代码。

问题等级：

- P0：系统无法运行 / 严重数据错误
- P1：核心功能错误
- P2：一般缺陷
- P3：优化建议

## 修复循环限制

默认最多进行 **2 轮 Review → 修复**。

```text
Review
 ↓
P0/P1？
 ↓
修复
 ↓
Review
 ↓
仍有 P0/P1？
 ↓
最多再修复一次
```

如果两轮后仍存在 P0/P1：

**停止自动循环并向用户报告。**

禁止无限：

```text
Review → 修复 → Review → 修复 → Review → ...
```

---

# 8. 工具调用规范

Agent 使用工具时遵循“最小必要原则”。

## 8.1 文件读取

只读取与当前任务相关的文件。

禁止为了“了解项目”而无目的读取整个仓库。

---

## 8.2 搜索

搜索必须有明确目的。

如果已经获得足够信息：

> 立即停止搜索。

禁止重复执行相同或等价搜索。

---

## 8.3 Shell

执行命令前确认：

- 命令是否必要；
- 是否已经执行过；
- 是否会产生副作用。

如果命令成功：

> 不重复执行，除非后续信息证明有必要。

---

## 8.4 验证

验证应与修改直接相关。

例如修改 parser：

```text
修改 parser
↓
运行 parser 测试
```

不要因为修改一个文件就自动运行整个项目所有测试。

只有在阶段完成或用户明确要求时才执行全量验证。

---

# 9. 防止 Agent 无限循环

Agent 必须遵循：

> **每一个行动都必须增加新的信息或产生新的结果。**

如果连续两次行动没有获得新的有效信息：

**停止当前循环并重新评估。**

出现以下情况时禁止继续机械执行：

- 相同命令连续失败；
- 相同文件重复读取；
- 相同搜索重复执行；
- 工具返回完全相同结果；
- 已经满足完成条件；
- 已经可以回答用户问题。

此时应：

```text
停止工具调用
↓
总结当前状态
↓
报告阻塞原因
```

而不是继续尝试。

---

# 10. 用户可见输出规范

用户主要使用中文。

因此：

- 与用户沟通默认使用中文；
- 最终报告默认使用中文；
- 解释错误默认使用中文；
- 不输出内部 reasoning；
- 不展示内部工具编排过程；
- 不连续输出 “Let's run / Let's execute / Let's proceed” 等内部工作文本。

代码、命令、Git commit message、变量名等按照项目规范使用英文。

---

# 11. Git 规范

所有 Git 操作由主 Agent 执行。

子 Agent：

> **禁止执行任何 Git 操作。**

## 分支

阶段开发：

```text
phase/{N}-{short-description}
```

例如：

```text
phase/1-backend-skeleton
phase/2-tag-extraction
phase/5-frontend-ui
```

Hotfix：

```text
hotfix/{short-description}
```

---

## Commit

每完成一个独立功能模块立即 commit。

格式：

```text
{type}: {description}
```

type：

```text
feat
fix
refactor
test
docs
```

description 使用英文。

---

## 合并

合并前：

```text
git rebase main
```

然后：

```text
git checkout main
git merge --no-ff phase/{N}-{desc}
```

合并前必须完成相关测试。

---

# 12. AGENTS.md 修改规则

AGENTS.md 是项目事实源，但：

**普通代码任务禁止修改 AGENTS.md。**

只有以下情况可以修改：

1. 阶段计划发生变化；
2. 阶段完成；
3. 架构发生正式变化；
4. 用户明确要求修改项目规范。

修改 AGENTS.md 后必须说明：

- 修改原因；
- 修改内容；
- 对后续 Agent 行为的影响。

---

# 13. 阶段完成标准

一个阶段只有同时满足以下条件才算完成：

1. 目标功能实现；
2. 相关测试通过；
3. 没有未解决的 P0/P1；
4. 实际实现与阶段计划一致；
5. 阶段总结已记录。

阶段完成后：

```text
docs/phases/phase-N.md
```

记录：

- 实际完成内容；
- 修改文件；
- 测试结果；
- 与原计划的偏差；
- 遗留问题。

然后更新 AGENTS.md 的阶段变更记录。

---

# 14. 当前项目阶段

## 阶段 1 — 后端骨架 + PDF 解析

状态：已完成

## 阶段 2 — 标签提取
状态：已完成

## 阶段 3 — 知识图谱 + 向量存储

状态：已完成（2026-09-07）

## 阶段 4 — 实验建议 Agent

状态：已完成（2026-09-08）

## 阶段 5 — 前端界面

状态：已完成（2026-09-08）

## 阶段 6 — 测试 + 打磨

状态：已完成（2026-09-09）

## 阶段 7 — Qdrant 混合检索升级

状态：已完成（2026-09-10）

## 阶段 8 — 知识图谱 v2

状态：已完成（2026-09-13）

## 阶段 9 — 实验建议工作台与上下文记忆

状态：已完成（2026-09-13）

## 阶段 10 — 自主 Agent 状态与持久化底座

状态：已完成（2026-09-18）

完成总结：`docs/phases/phase-10.md`

## 阶段 11 — Tool Registry、Policy 与 Gateway

状态：已完成（2026-09-18）

完成总结：`docs/phases/phase-11.md`

## 阶段 12 — Orchestrator、LLM Roles 与 Memory

状态：已完成（2026-09-18）

完成总结：`docs/phases/phase-12.md`

## 阶段 13 — Agent API、SSE 与前端工作台

状态：已完成（2026-09-18）

完成总结：`docs/phases/phase-13.md`

## 阶段 14 — Native Function Calling

状态：已完成（2026-09-19）

完成总结：`docs/phases/phase-14.md`

## 阶段 15 — v2 架构升级

状态：已完成（2026-09-25）

v1 SQLite/Neo4j/旧 Vite 前端与旧 Agent Runtime 已删除。当前运行入口为
Next.js + FastAPI + Postgres + Redis + Qdrant + LangGraph。

完成总结：`docs/phases/phase-15.md`

## 阶段 16 — v2 质量与检索优化

状态：已完成（2026-10-08）

完成总结：`docs/phases/phase-16.md`

规划文档：`docs/plans/phase-16.md`

## 阶段 17 — Agent 运行边界与工程可靠性优化

状态：已完成（2026-10-08）

目录结构已统一为 `backend/app/{api,agent,models,repositories,services}`，
其中 `agent` 按 `mcp/memory/middleware/runtime/skills/subagents/tools` 分模块组织，
不再保留 `app.v2` 命名空间。

完成总结：`docs/phases/phase-17.md`

规划文档：`docs/plans/phase-17.md`

---

## 阶段 18 — 内部 MCP Server 与业务工具统一接入

状态：进行中（2026-10-10）

实施记录：`docs/phases/phase-18.md`（代码与本地回归已落地，真实环境验收待完成）。

2026-10-11：真实 MCP/数据库/向量检索/模型/SSE 部分验收已通过，并修复空库初始迁移。
本轮使用 Postgres 15.19；目标 16、完整容器部署及剩余故障演练未完成，禁止提前登记完成。

规划文档：`docs/plans/phase-18.md`

实施边界：9 个业务工具统一迁入独立内部 MCP Server；信息补充与子 Agent 委派
保留 Runtime 本地控制，子 Agent 的业务调用同样经过 MCP。保持共享论文库，
补齐写工具持久化幂等与审批绑定。本阶段不实现沙箱或第三方 MCP 接入。
实施中不得保留业务工具本地 fallback；完成状态以真实协议、权限、幂等和集成
验收为依据，基础设施阻塞必须记录，不得以模拟测试代替真实环境验收。

---

## 阶段 19 — 持久化 Sandbox 与论文写作工作区

状态：进行中（2026-10-12）

规划文档：`docs/plans/phase-19.md`

实施记录：`docs/phases/phase-19.md`

实施边界：保留 LangGraph 与内部 MCP 业务工具；新增 OpenSandbox 适配、持久化
用户项目、技能不可变版本及逐段 LaTeX 写作工作台。沙箱默认关闭，子 Agent 不获得
Shell 或工作区修改权限。2026-10-12 用户要求先实施、测试留后；本轮不执行真实环境
测试，未完成验证和学校模板验收前不得登记阶段完成。阶段 18 状态和验收结论保持不变。

---

## 阶段 20 — 会话 Checkpoint 与项目工作笔记

状态：进行中（2026-10-12）

规划文档：`docs/plans/phase-20.md`

实施记录：`docs/phases/phase-20.md`

实施边界：保留完整 LangGraph Runtime 与内部 MCP；会话采用固定项目和稳定
thread_id，Checkpoint 为新会话历史事实源，持久 Run 队列同会话串行。
历史读取采用不可执行 DeepAgents facade；长期笔记使用用户级 StoreBackend
虚拟路由、不可变 revision 和独立可重试更新任务。正文继续沿用工作区版本机制。
生产持久化失败不得自动回退内存，测试可显式注入内存实现。
本轮实施与离线定向回归已落地；真实 PostgreSQL/MCP/沙箱恢复验收与旧会话维护
切换尚未执行，不得登记阶段完成。阶段 18、19 的状态及验收结论保持不变。

---

## 阶段 21 — Agent 主图与 Run 状态机集中化重构

状态：进行中（2026-10-14）

规划文档：`docs/plans/phase-21.md`

实施记录：`docs/phases/phase-21.md`

实施边界：Agent 图与 Run 生命周期设计独立到 `agent/state` 包，项目控制的全部
图边、路由条件与优先级、Run 转移规则与守卫集中定义于 `definitions.py`。
Middleware 的增删及顺序调整必须修改集中定义；Run 状态写入统一走事务转移入口，
非法转移立即拒绝。本阶段保持现有合法业务流程，不新增反思／评估循环。
新图版本为 `agent-state-v1`，不保留旧执行版本；仅在本地开发／验收部署通过独立
维护流程清理所有用户的旧会话与项目工作笔记及历史，保留论文库、项目、正文版本、
候选稿、材料、技能和独立用户画像。已启动集中定义、图编译与事务转移入口重构；
真实 PostgreSQL 16 验收、实际迁移和本地维护清理尚未完成，不得登记阶段完成。
阶段 18、19、20 的状态和验收结论保持不变。

---

## 阶段 22 — 统一研究对话平台

状态：进行中（2026-10-16）

规划文档：`docs/plans/phase-22.md`

实施记录：`docs/phases/phase-22.md`

实施边界：实验建议与 Agent 合并为固定项目的 `/chat` 对话，统一使用现有
LangGraph、Run 队列与 Checkpoint。MCP contract 2 新增只读项目材料解析；
外部检索必须受每个 Run 固定选项和服务端权限共同限制。自然语言工作区任务
仍需明确范围的执行授权，正式正文候选单独接受；沙箱默认关闭。
保留 `agent-state-v1` 和既有历史，不执行旧会话或工作笔记清理。
2026-10-16：本轮实现与定向回归落地，已通过隔离 PostgreSQL 16.15 迁移/事务、
真实材料 MCP、模型流式及实验卡片 Checkpoint 恢复；完整沙箱与全容器发布仍未验收。
真实 PostgreSQL/MCP/模型/Redis/SSE 与沙箱链路验收未完成前不得登记阶段完成。
2026-10-16 应用部署补充：用户确认数据库迁移完成，并提供 `localhost:8080/chat`
基本问答与自动标题截图；迁移 revision 未独立复核。Markdown 原始标记显示问题待修复，
应用环境的历史恢复、材料/权限、队列和完整工作区链路仍待验收，阶段继续保持进行中。
阶段 18–21 的状态及验收结论保持不变。

---

## 阶段 23 — 写作工作台与研究对话展示

状态：进行中（2026-10-16）

规划文档：`docs/plans/phase-23.md`

实施记录：`docs/phases/phase-23.md`

实施边界：`/draft` 升级为多文件代码/PDF 工作台，人工保存到不可变草稿修订，
Agent 候选经三方合并后审阅，所有文件整体接受为正式版本。写作入队固定草稿、
基础版本和技能，编译按钮创建确定性持久 Run，不经过模型；结果未知不得自动重放。
统一安全 Markdown 和真实事件时间线，保留会话、工作笔记及 `agent-state-v1` 历史。
核心实现与定向回归已落地；本机 Sandbox 镜像下载/构建及真实隔离、编译、
应用全链路验收尚未完成。沙箱保持默认关闭，未迁移应用工作区或清理既有数据，
不得登记阶段完成。阶段 18–22 的状态及验收结论保持不变。

---

## 阶段 24 — 用户级持久沙箱与异步 Agent 工作区

状态：进行中（2026-10-17）

规划文档：`docs/plans/phase-24.md`

实施记录：`docs/phases/phase-24.md`

实施边界：每用户一个稳定逻辑沙箱及持久文件，活跃续约、空闲回收；会话共享
公共目录及当前授权项目视图，checkpoint 仍按 thread 隔离。统一 Sandbox/记忆
文件路由、generation 代理恢复、预热和 manifest 增量同步。主任务按用户串行，
最多两个持久子任务并行推理，沙箱命令串行；子任务仅写独立输出目录。
每实例 1 CPU / 1 GiB，全局最多两个实例，沿用任务级授权与正式稿候选接受。
本轮仅实施及离线回归，不创建真实沙箱、不执行应用迁移或数据切换；保留
既有数据与历史，未知命令不自动重放。真实生命周期、隔离及编译验收完成前
不得登记阶段完成。阶段 18–23 的状态及验收结论保持不变。

2026-10-17：用户级沙箱绑定、稳定代理、文件/记忆路由、manifest、异步子任务、
共享文件及项目指令界面已实施并进行离线定向回归。新能力默认关闭，未执行应用迁移、
目录切换或真实沙箱创建；真实生命周期、隔离、恢复及 1 GiB 中文 LaTeX 编译仍待验收。

2026-10-17 后续真实验收：用户明确授权在独立数据库、目录、用户和沙箱中执行。
PostgreSQL 16、真实 1 GiB 中文编译、隔离/复用/续约及页面共享文件等已有通过证据；
应用确定性编译缺少持久授权记录，返回 403，仍有 P1；断网后的替代实例创建发生
Docker Desktop 端口冲突。完整结论见 `docs/testing/phase24-acceptance-2026-10-17.md`。
整体未通过，普通部署保持关闭；未迁移、清理或切换原应用数据，阶段 18–23 保持不变。

---

## 阶段 25 — 主 Agent 治理与专业子 Agent 协作

状态：进行中（2026-10-18）

规划文档：`docs/plans/phase-25.md`

实施记录：`docs/phases/phase-25.md`

实施边界：主 Agent 负责规划、调度、分级审核、整合和记忆；资料、写作、实验
三个专业角色按任务启动，最多两个子任务并行。专业任务统一委派；资料只用内部
论文库和项目材料，实验角色不执行代码，写作只提交独立候选。所有跨角色交接
经过主 Agent；仅审核通过结果可交接或合入，每任务最多两轮返工，缺输入直接
报告阻塞。主 Agent 选择并固定项目维护 Skill 版本，子 Agent 按需只读加载；
格式/引用标识/权限由程序检查，专业质量由主 Agent 审核。执行授权和正式正文接受
沿用既有边界。保留 `agent-state-v1`、所有历史与数据，不执行清理或应用部署。
代码和定向回归完成不等于真实模型/MCP/PostgreSQL/沙箱全链路验收完成；阶段
18–24 的状态和验收结论保持不变。

---

## 阶段 26 — 长期记忆有效性、相关性召回与治理完善

状态：进行中（2026-10-29）。

规划文档：`docs/plans/phase-26.md`

实施记录：`docs/phases/phase-26.md`

实施边界：长期记忆以 PostgreSQL 结构化条目、不可变来源修订及遗忘抑制为权威，
Qdrant 独立版本化 collection 只提供候选标识，最终回查权限、版本、状态和有效期。
输入逐事件后台提取，不持有沙箱锁等待模型，不在对话开始前执行更新任务。
明确用户更正可在来源和版本校验后替代旧值，固定项及不明确冲突需确认；模型写入
只能提出受治理建议，子 Agent 不写长期记忆，仅接收主 Agent 分配的记忆引用。
保留自由笔记、章节进度、草稿/正式版本、原会话及 `agent-state-v1`。
项目按 off → shadow → on 切换，默认 off；影子模式不改变模型输入。
本轮实施与离线验证不代表真实 PostgreSQL/Qdrant/模型及数据切换验收完成，未执行
应用迁移、历史数据清理、普通部署或线上 A/B。阶段 18–25 的状态及结论保持原样。

2026-10-29 上下文管理补充：已按
`docs/plans/context-compression-and-history-retrieval.md` 实施独立上下文预算/摘要状态、
历史检索与回读、临时支线和手动整理队列。集中图保留 `agent-state-v1` 及旧节点恢复身份，
准备结果先 Checkpoint，再进入模型节点；`context_recovery` 继续同一个 Run。
新增能力默认关闭，0018 迁移、历史回填和真实验收需独立执行，不得将离线回归视为
真实模型、PostgreSQL、Qdrant 验收通过。实施记录：
`docs/changes/2026-10-29-context-management.md`。阶段 18–26 状态与结论保持不变。

---

## 阶段 27 — Neo4j GraphRAG

状态：进行中（2026-11-16）。

规划文档：`docs/plans/phase-27.md`

实施记录：`docs/phases/phase-27.md`

共享论文的标签关联检索、两跳跨论文方法演进及带原文的实验条件对比已接入内部 MCP，默认关闭。Neo4j 提供候选关系，PostgreSQL 复查当前论文、标签和原文证据。入库及删除已接入持久任务自动同步，维护命令支持按版本回填、对账和带核验水位的原子发布。新研究 Run 固定读取版本。片段检索支持后台影子对照，影子结果不进入回答。数据库迁移尚未应用，真实环境验收仍待完成。

---

# 15. 阶段任务执行模板

主 Agent 接收到阶段任务后：

```text
1. 确认目标
2. 检查当前代码状态
3. 确认任务边界
4. 判断是否需要子 Agent
5. 制定最小执行计划
6. 实施
7. 进行针对性验证
8. Review
9. 修复必要问题
10. 输出结果
```

### 终止条件

满足以下任一条件即可结束当前任务：

- 用户要求的功能已经完成；
- 验证已经通过；
- 无法继续且存在明确阻塞；
- 需要用户提供额外信息；
- 自动修复达到规定次数。

**不要为了继续使用工具而继续使用工具。**

---

# 16. 项目知识图谱 Schema

### 概念节点

```text
Paper
Direction
Method
```

### 概念关系

```text
Paper -[:BELONGS_TO]-> Direction
Paper -[:PROPOSES]-> Method
Paper -[:COMPARES_WITH]-> Method
Method -[:IMPROVES_ON]-> Method
```

`Dataset`、`Innovation`、`Result` 不单独建表，相关信息保存在 `Paper` 的 JSONB 属性中：

```text
raw_keywords
directions
proposed_methods
compared_methods
innovations
datasets
result_summaries
method_improvements
```

---

# 17. 核心业务流程

```text
论文 PDF
  ↓
PDF 解析
  ↓
文本清洗
  ↓
Chunk
  ↓
LLM 标签提取
  ↓
TagSet
  ├── Direction
  ├── Method
  ├── Dataset
  ├── Innovation
  └── Result
  ↓
Postgres       Qdrant
关系表         dense + BM25
        ↓
        ↓
用户实验方向问题
        ↓
加载 thread 最近消息 / rolling summary / 全局画像 / thread 局部画像
        ↓
Query Rewrite
        ↓
混合检索 Top-K（RRF 融合）
        ↓
图谱多跳查询
        ↓
结构化 Context
        ↓
LLM
        ↓
实验建议报告
        ↓
Postgres / Redis 持久化 thread / message / run / event / memory
        ↓
提取待确认研究画像建议
```

---

# 18. 最重要的 Agent 原则

1. **先理解，再行动。**
2. **按独立任务边界选择协作方式，有需要可以唤起子 Agent。**
3. **能一次工具调用完成，就不要重复调用。**
4. **完成条件明确后立即停止。**
5. **Review 有上限，不允许无限修复循环。**
6. **AGENTS.md 描述项目规则，不描述模型内部推理。**
7. **用户沟通默认使用中文。**
8. **工具失败时报告失败原因，不进行无意义重试。**
9. **不因为“还有上下文”就继续工作。**
10. **任何自动化流程都必须存在明确终止条件。**
