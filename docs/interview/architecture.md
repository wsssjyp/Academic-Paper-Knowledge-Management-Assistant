# 总体架构与核心链路

截至 2026-10-18 的源码与文档快照。本文描述已存在的设计与实现；真实验收范围见[资料首页](README.md)，优化设想另作标注。

## 1. 用一句话解释项目

论文助手把论文 PDF 转成可检索、可引用的知识库，通过有持久状态和权限约束的 Agent 完成研究讨论、实验建议与写作候选，再由用户确认正式正文。

输入包括论文、项目材料、问题和写作要求；输出包括证据支持的建议、研究结论、待接受候选稿和编译产物。系统需要处理长任务、外部调用失败、多人资源归属，以及人工编辑与模型输出之间的冲突。

## 2. 总体架构图

```mermaid
flowchart TB
    U[用户] --> GW[Nginx 统一入口]
    GW --> WEB[Next.js / React 工作台]
    GW --> API[FastAPI API]
    WEB -->|HTTP 请求 / SSE 事件| API
    API --> AUTH[身份认证 / 资源归属 / 范围授权]
    API --> UP[上传与论文摄取]
    API --> QUEUE[PostgreSQL 持久 Run 队列]
    API --> WS[项目 / 材料 / 草稿 / 正式版本]
    UP --> REDIS[Redis Streams]
    QUEUE -.入队通知.-> REDIS
    REDIS --> WORKER[后台 Worker]
    WORKER --> INGEST[解析 / 标签 / 建索引]
    WORKER --> RUN[RunManager]
    QUEUE -->|SQL 兜底调度| RUN
    RUN --> GRAPH[LangGraph 主 Agent]
    GRAPH --> CHILD[持久专业子任务 / 主 Agent 审核]
    GRAPH --> GOVERN[工具治理 / 参数校验 / 审批]
    CHILD --> GOVERN
    GOVERN --> MCP[独立内部 MCP Server]
    MCP --> RET[论文检索 / 精确读取 / 关系查询]
    GRAPH --> MODEL[OpenAI 兼容聊天模型]
    INGEST --> EMB[Embedding API]
    RET --> EMB
    INGEST --> PG[(PostgreSQL)]
    RET --> PG
    INGEST --> QD[(Qdrant dense + sparse)]
    RET --> QD
    GRAPH --> CP[(PostgreSQL Checkpoint / Store)]
    RUN --> PG
    WS --> PG
    GOVERN --> EXEC[工作区授权与操作记录]
    EXEC --> SB[可选 OpenSandbox]
    SB --> FILES[用户持久文件 / 项目视图 / 独立任务输出]
    RUN --> EVT[PostgreSQL 事件与交付记录]
    EVT -->|SSE / 按 seq 补拉| API
```

图中是逻辑模块，不表示每个方框都是独立部署服务。当前 Compose 主要组织 PostgreSQL、Redis、Qdrant、migration、MCP、backend、web 和网关；后台 Worker 由后端的 WorkerSupervisor 管理。OpenSandbox 控制面独立部署，是可选能力。

**架构定位**：以模块化后端为核心，拆出内部工具服务与执行环境。不能仅凭多个容器就称为成熟微服务体系；当前没有材料证明已具备服务网格、跨地域容灾或大规模自动扩缩容。

## 3. 分层与职责

| 层 | 技术/目录 | 职责 | 为什么这样划分 |
| --- | --- | --- | --- |
| 展示 | `web/app`、`web/components` | `/chat` 研究对话、`/draft` 写作、论文库与图谱 | 展示流式内容、审批和任务状态 |
| API | `backend/app/api` | 请求模型、认证、资源查询、Run 创建/恢复/取消、事件读取 | 让 HTTP 协议与内部业务隔离 |
| 业务服务 | `services`、`workspaces` | 解析、摄取、检索、版本、材料、编译 | 明确业务边界和副作用 |
| Agent | `agent/runtime`、`state`、`middleware` | 模型循环、路由、预算、生命周期与中断 | 把开放式模型行为放在可控流程内 |
| 工具服务 | `agent/mcp`、`mcp_tools` | 工具发现、契约校验、认证和业务执行 | 独立验证工具边界 |
| 持久化 | `models`、`repositories`、Checkpoint/Store | 关系数据、执行状态、审计、长期记忆 | 支持事务、重启恢复和可追踪修改 |
| 执行环境 | `agent/sandbox`、`deploy/sandbox` | 隔离执行、生命周期、持久文件 | 执行能力与模型推理分离 |

聊天和 Embedding 都使用 OpenAI 兼容接口，但这是接口形态，不表示都由 OpenAI 模型提供。项目规范中的默认聊天模型为 DeepSeek，Embedding 为百炼 qwen3.7-text-embedding-flash；具体运行值由配置决定，本次没有读取私密 `.env`。

## 4. 三条必须能脱稿讲清的链路

### 4.1 论文入库

```text
上传 PDF
→ 校验大小/扩展名、保存临时文件
→ 接收阶段在线程中预解析，获得元数据与去重键
→ PostgreSQL 写 Paper/Upload，状态 queued
→ Redis Streams 通知摄取 Worker
→ Worker 再解析、清洗、生成带页码的 Chunk
→ LLM 提取结构化标签
→ PostgreSQL 写标签、关系、Chunk 与 BM25 统计
→ Embedding + Qdrant dense/sparse 写入
→ ready；异常则记录 failed
```

**容易答错的细节**：不是所有解析都发生在后台。`accept_upload` 已调用 `parse_pdf`，后台 `process` 再解析并做标签与索引。`asyncio.to_thread` 让阻塞工作离开事件循环，但请求仍会等待预解析结束。

去重采用两类信息：文件 SHA-256 用于内容指纹；业务去重键优先 arXiv ID，否则使用标题、第一作者和年份拼接后的 MD5。这里 MD5 用于标识归并，不能用于密码存储，也不能声称能完美识别不同排版或论文修订。

当前 Chunk 默认上限 8000 字符、重叠 500 字符，**字符不等于 token**。页码、chunk_id、paper_id 为后续引用和精确读取提供定位。

源码：[ingestion.py](../../backend/app/services/ingestion.py)、[parser.py](../../backend/app/services/parser.py)、[tag_extractor.py](../../backend/app/services/tag_extractor.py)。

### 4.2 研究对话与专业协作

```text
创建绑定项目的 Thread
→ 提交目标与固定研究选项，带幂等键创建 Run
→ PostgreSQL queued，Redis 通知 Worker
→ RunManager 获取执行锁、核对队首与 active Run
→ 加载稳定 thread_id 的 Checkpoint、相关记忆和项目上下文
→ LangGraph 主 Agent 规划
→ 按需派发 researcher / writer / experimenter
→ 角色受限的工具经治理调用内部 MCP
→ 子任务结构化交付，主 Agent 接受、返工或记录阻塞
→ 校验证据与最终回答
→ 持久完成状态、结果与交付
→ SSE 展示；笔记更新独立处理
```

普通交流和确定性操作可以不委派。`specialists-v1` 下，专业任务按计划要求取得已审核角色结果，或明确记录阻塞；并不是每个问题都同时启用三个角色。

资料角色只查内部论文库和项目材料；实验角色可解读和设计方案，但不执行代码；写作角色提交独立候选，只在授权范围写自身输出。子任务不能递归派发，也没有独立长期记忆。主 Agent 负责跨角色交接和最终整合。

并发分三层理解：

| 层次 | 当前机制 |
| --- | --- |
| 同一 Thread | SQL 队列顺序、active Run 与事务守卫 |
| 主执行互斥 | 默认按 Thread 的 PostgreSQL advisory lock；启用用户沙箱模式时按用户加锁 |
| 专业子任务 | 独立持久队列，最多两个并行，租约 token 校验 |
| 沙箱命令 | 用户执行边界内串行，避免共享工作区竞争 |

源码：[runs.py](../../backend/app/api/runs.py)、[run_manager.py](../../backend/app/agent/runtime/run_manager.py)、[roles.py](../../backend/app/agent/subagents/roles.py)、[durable.py](../../backend/app/agent/subagents/durable.py)。

### 4.3 写作候选、人工编辑与正式正文

```text
读取固定正文基础版本 + 草稿 revision + 技能版本
→ 明确授权任务目标和范围
→ Agent 生成候选
→ 主 Agent 审核 writer 交付
→ 以 base/current/incoming 三方合并进入草稿
→ 冲突展示并人工处理
→ 整体接受全部文件，产生新正式版本
```

人工保存新增不可变草稿 revision；候选和正式稿各有来源及基础版本。保存检查 base_revision，正式接受再检查基础正式版本；过期返回 409，防止覆盖他人的修改。

当前三方合并基于行级差异：不相交修改可合并，相交修改产生冲突。它不能证明 LaTeX 语义正确，也不等于完整 Git 合并算法。

编译存在两条历史实现路径：确定性 compile Run 按设计绕过模型；Agent 工具编译可生成回执和 PDF。**当前前端手动编译按钮已经移除，原确定性编译授权缺陷仍在阶段记录中保留**。不要把已有 PDF 预览成功解释为该入口已经修复。

源码：[drafts.py](../../backend/app/workspaces/drafts.py)、[compilation.py](../../backend/app/workspaces/compilation.py)、[阶段 24 后续记录](../phases/phase-24.md)。

## 5. 存储分工与事实来源

| 数据 | 保存位置 | 面试中应强调的约束 |
| --- | --- | --- |
| 论文、标签、Chunk、关系 | PostgreSQL | 共享论文库；关系查询围绕明确领域模型 |
| dense/sparse 检索向量与 payload | Qdrant | 搜索索引，不能替代业务数据库事务 |
| BM25 词表、DF、文档长度等 | PostgreSQL JSONB | 索引构建与查询使用同一持久统计 |
| Thread、Run、队列序号、生命周期 | PostgreSQL | 幂等约束、锁、集中守卫 |
| 执行历史与恢复点 | PostgreSQL LangGraph Checkpoint | 稳定 thread_id，图版本受限 |
| 画像与项目笔记 | PostgreSQL LangGraph Store 等持久记录 | 来源、revision、人工修改优先 |
| 事件 | PostgreSQL append-only Event | 每 Run 的 seq 唯一且递增，可补拉 |
| 异步消息 | Redis Streams | Agent Run 的持久事实仍在 SQL |
| 草稿/正式版本/候选元数据 | PostgreSQL | 不可变 revision、显式接受 |
| 原 PDF、工作区资源、运行产物 | 配置的文件目录/持久卷 | 与元数据一致性、授权和保留期一起管理 |

主要关系模型：

```text
Paper --BELONGS_TO--> Direction
Paper --PROPOSES--> Method
Paper --COMPARES_WITH--> Method
Method --IMPROVES_ON--> Method
```

Dataset、Innovation、Result 等保存在 Paper 的 JSONB 属性中，不是三个独立业务实体表。当前 `graph_subgraph` 是有界领域子图查询，depth>1 补取方法改进关系，不能表述为任意深度递归遍历。

源码：[orm.py](../../backend/app/models/orm.py)、[paper.py](../../backend/app/repositories/paper.py)、[workspace.py](../../backend/app/models/workspace.py)。

## 6. 检索结构与真实实现

```text
query
├─ Embedding → dense/COSINE → 候选列表 A
└─ BM25 词表与统计 → sparse → 候选列表 B
                 ↓
          应用层 RRF，按 chunk_id 合并
                 ↓
      Top-K + 页码/来源 + 按需精确读取/关系查询
```

每路候选数是 `max(4*k, 20)`，RRF 常数为 60。目前源码先 await dense，再 await sparse，不能说两路已并行；也不是调用 Qdrant 原生 fusion。Qdrant 支持融合查询，但库能力与项目使用方式必须分开。参考：[Qdrant Hybrid Queries](https://qdrant.tech/documentation/search/hybrid-queries/)。

BM25 当前 tokenizer 提取小写英文字母与数字，中文词法召回有明确限制。新增/删除文档会影响语料统计，当前索引路径包含全量 sparse 刷新，规模扩大时是值得优化的成本点。这里没有测量数据，不能给出虚构吞吐或耗时。

源码：[vector_store.py](../../backend/app/services/vector_store.py)、[bm25.py](../../backend/app/services/bm25.py)。

## 7. Agent 图与 Run 状态机是两个层次

图节点描述“接下来做什么”：

```mermaid
flowchart LR
    START[START] --> BEFORE[前置 Middleware]
    BEFORE --> C[context]
    C --> A[agent]
    A -->|待审批优先| P[approval]
    P --> T[tools]
    A -->|工具调用| T
    A -->|已有最终回答| V[validate]
    A -->|继续模型调用| A
    T -->|集中路由| A
    T -->|待审批| P
    T -->|最终回答| V
    V --> AFTER[后置 Middleware]
    AFTER --> F[finalize]
    F --> END[END]
```

图是简化视图；条件路由的实际优先级为 `approval > tools > validate > agent`。预算、取消和授权等控制发生在运行入口与节点执行中，不能仅从图上推断无限循环。

Run 状态描述“这次业务执行处于什么阶段”：

```text
queued → running → completed
           ├→ waiting_for_approval → running
           └→ waiting_for_input    → running
另有 failed / cancelled / interrupted
```

`definitions.py` 是图边、路由、Middleware 顺序及 Run 转移守卫的集中来源；`compiler.py` 校验/绑定图；`lifecycle.py` 在调用者事务内锁 Thread、Run，核对事实，再写状态、revision 与审计事件。

Checkpoint 保存图状态，Run 表保存业务生命周期；二者依靠观测、校验和协调衔接，不能声称它们与所有外部副作用在一个数据库事务里自动原子提交。

源码：[definitions.py](../../backend/app/agent/state/definitions.py)、[lifecycle.py](../../backend/app/agent/state/lifecycle.py)、[compiler.py](../../backend/app/agent/state/compiler.py)。

## 8. MCP、治理与沙箱边界

| 名称 | 解决的问题 | 项目实现 |
| --- | --- | --- |
| Function Calling | 模型表达要调用什么及参数 | 结构化调用提议，随后服务端校验 |
| MCP | 工具发现和调用协议 | 独立内部服务，contract 2，共 10 项业务契约 |
| Tool Governance | 当前调用是否允许、是否超预算 | 白名单、模式/意图、审批、参数、次数/时间限制 |
| Skill | 专业任务方法和规范 | 项目维护技能固定版本/hash/内容快照 |
| Sandbox | 程序实际在哪里执行 | OpenSandbox 生命周期、用户持久文件、授权视图 |

当前内部工具包括检索、Chunk/论文精确读取、项目材料读取、关系查询与受审批的关系创建。**并非所有工具都移入 MCP**：信息补充、委派等控制留在 Runtime，工作区执行也有独立本地集成。

内部服务凭据采用 HMAC 签名、受众与过期校验；它不是终端用户 OAuth。写操作通过 operation_id、参数摘要和持久审批绑定，防止批准 A 后换成 B。MCP 启动握手/契约失败不回退本地业务工具，避免绕过同一治理边界。

用户级沙箱按设计为每用户稳定逻辑绑定、持久文件、实例 generation、活跃续约与空闲回收；目标每实例 1 CPU/1 GiB、全局最多两个实例。逻辑身份稳定不代表容器永久不销毁，也不表示跨会话可随意访问全部项目文件。真实生命周期与恢复仍须结合验收缺口表述。

源码：[contracts.py](../../backend/app/mcp_tools/contracts.py)、[security.py](../../backend/app/mcp_tools/security.py)、[tool_operations.py](../../backend/app/repositories/tool_operations.py)、[persistent.py](../../backend/app/agent/sandbox/persistent.py)。协议角色参考：[MCP Architecture](https://modelcontextprotocol.io/specification/2025-11-25/architecture)。

## 9. 可靠性现状与改进方向

以下“改进”是面试讨论方案，不是本轮已实施功能。

| 问题 | 已有机制 | 尚不能保证 / 下一步 |
| --- | --- | --- |
| Run SQL 提交后 Redis 通知失败 | SQL queued 保留，Worker 周期 dispatch | 仍需监控队列年龄和恢复延迟 |
| 摄取处理失败 | failed 状态和错误记录 | 通用 consume 在 finally XACK，不能依赖 PEL 自动重试；可设计摄取 SQL 队列、重试和死信 |
| PostgreSQL/Qdrant 双写 | 确定性 ID、状态、索引同步逻辑 | 非跨库原子事务；可引入索引版本、Outbox 和对账重建 |
| 旧 Worker 迟到 | 子任务租约 token、状态及有效期检查 | 完成写回受限不自动等于所有外部写都具备 fencing |
| 命令结果未知 | 操作记录与阻止自动重放 | 必须查询回执、隔离/协调后再明确发起新任务 |
| SSE 断线 | SQL 事件 seq、Last-Event-ID/after_seq | 客户端要去重；每连接轮询数据库有扩展成本 |
| 长上下文 | 完整历史保留，模型输入投影、摘要、Artifact 引用 | 估算预算不是精确 tokenizer，摘要有信息损失 |
| 生成引用 | 证据 ID/位置校验 | 来源存在不能证明结论被来源支持，需要语义评估 |

源码：[redis_streams.py](../../backend/app/services/redis_streams.py)、[workers.py](../../backend/app/services/workers.py)、[events.py](../../backend/app/repositories/events.py)、[context.py](../../backend/app/agent/memory/context.py)。

## 10. 面试前最值得看的源码顺序

1. `services/ingestion.py` + `parser.py`：先讲清知识从哪里来。
2. `services/vector_store.py` + `bm25.py`：讲清为什么能查到。
3. `api/runs.py` + `runtime/run_manager.py`：讲清任务怎么进、怎么恢复、怎么交付。
4. `state/definitions.py` + `lifecycle.py`：讲清规则如何集中与事务化。
5. `mcp_tools/contracts.py` + `repositories/tool_operations.py`：讲清工具与审批。
6. `subagents/roles.py` + `durable.py`：讲清分工、交接、审核、租约。
7. `memory/context.py` + `resources.py`：讲清历史与上下文的区别。
8. `workspaces/drafts.py` + `web/components/ResearchChat.tsx`：讲清人机协作和前端状态恢复。
