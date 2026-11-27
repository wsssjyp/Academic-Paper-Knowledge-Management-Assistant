# 论文助手：针对性八股与项目深挖 10 题

整理日期：2026-10-28。默认面向 AI 应用开发、Agent/RAG 工程与 Python 后端岗位；未提供目标 JD，因此不推测特定公司的考题概率。

本轮定向核对检索、摄取、状态机、运行调度、MCP 操作记录、事件流、专业子任务和持久沙箱源码，并参考既有面试资料和近期部署记录。代码知识图谱工具未连接，采用源码回退；未运行测试或重新执行真实环境验收。下面明确区分已读到的实现与可讨论的改进。

## 项目分析与答题定位

项目已从论文入库与检索扩展为研究对话和写作工作台。适合用于面试的主线是：论文证据如何进入检索系统，Agent 如何使用工具，长任务如何在并发、审批和故障下保持可解释的状态。

| 主线 | 源码体现 | 应掌握的基础知识 |
| --- | --- | --- |
| 论文检索 | PostgreSQL 关系数据、Qdrant dense/BM25 sparse、应用层 RRF | 向量相似度、BM25、排名融合、检索评测 |
| 异步后端 | FastAPI、asyncio、线程卸载、后台消费者 | 事件循环、阻塞调用、GIL、线程与进程 |
| 长任务可靠性 | SQL Run 队列、集中状态机、行锁、advisory lock | ACID、MVCC、互斥、幂等、消息投递 |
| Agent 治理 | LangGraph、Checkpoint、Store、MCP、审批 | 状态恢复、协议与权限边界、外部副作用 |
| 协作与交付 | 专业角色、审核和返工上限、持久沙箱、事件补拉 | 最小权限、资源隔离、租约、版本与交付状态 |

每题练习顺序：用一句话回答原理，用项目实现解释机制，再用故障场景说明边界。难度表示题目的综合程度，不表示出现概率。

## Q1｜为什么同时用 dense 和 BM25？RRF 为什么不直接加分？

**难度：中等。考察：RAG、信息检索、评估。**

**参考回答：** dense 适合语义接近但措辞不同的查询；BM25 适合方法缩写、模型名等词项匹配。两路原始分数尺度不同，项目按排名做融合：`RRF(d) = Σ 1/(60 + rank_i(d))`，排名从 1 开始。它避免直接比较异构分数，但也丢掉原始分差，不能保证每个查询都比单路好。

**项目落点：** `hybrid_search` 各路取 `max(4*k, 20)` 个候选，再按 chunk 标识融合取 Top-K。当前两路是顺序调用；BM25 tokenizer 仅识别英文和数字，中文纯文本词法召回存在局限。这两点是源码事实，不应回答成已经并发召回或完整支持中文分词。

**连续追问：**

1. BM25 中 IDF、词频饱和、长度归一化分别解决什么？
2. 全部结果来自同一篇论文时，Chunk 命中率会不会高估有效证据覆盖？
3. 如何证明混合检索有收益？固定语料和标注问题集，对比 dense-only、BM25-only、RRF，分别观察论文级和 Chunk 级 Recall@K、MRR，以及引用支持率和延迟。

**易错：** RRF 分数不是正确率；调大 Top-K 也可能增加噪声和模型输入成本。没有测量数据时，不编造提升百分比。

源码：[检索与融合](../../backend/app/services/vector_store.py)、[BM25](../../backend/app/services/bm25.py)。原理：[Qdrant Hybrid Queries](https://qdrant.tech/documentation/search/hybrid-queries/)。

## Q2｜FastAPI 接口写成 async，就不会阻塞了吗？

**难度：基础到中等。考察：Python 并发、I/O 与 CPU 任务。**

**参考回答：** `async def` 允许协作式调度，但函数里的同步网络调用、文件操作或长时间计算仍可能占住事件循环。异步 I/O、把同步调用卸载到线程、采用独立进程或任务服务是不同手段，应按调用性质和测量结果选择。

**项目落点：** 摄取代码用 `asyncio.to_thread` 执行 PDF 解析、文件操作和同步标签提取；向量服务的异步函数中仍直接使用同步 Qdrant 客户端调用。因此“用了 FastAPI 和 async”不足以证明整个请求链没有阻塞点。

**连续追问：**

1. `await a(); await b()` 与并发启动两个任务有什么区别？
2. 线程卸载可以避免事件循环被同步调用占用，为什么不一定提高纯 Python CPU 计算的吞吐？回答时说明普通启用 GIL 的 CPython，以及扩展库释放 GIL 的例外。
3. 如何控制线程池、模型请求和数据库连接池的并发，避免上游限流和资源耗尽？

**易错：** 不要把“放入线程”说成“CPU 一定并行”，也不要在未验证库的线程安全和会话使用规则前直接并发共享对象。

源码：[摄取](../../backend/app/services/ingestion.py)、[向量调用](../../backend/app/services/vector_store.py)。原理：[Python asyncio.to_thread](https://docs.python.org/3/library/asyncio-task.html#asyncio.to_thread)。

## Q3｜有事务和 MVCC，为什么还需要行锁与 advisory lock？

**难度：困难。考察：数据库隔离、业务互斥、死锁。**

**参考回答：** 事务保证数据库修改的提交边界，MVCC 管理并发可见性，但“读取队首、判断是否空闲、再领取任务”这样的业务约束仍需要显式协调。行锁保护具体记录；advisory lock 可以按业务键协调跨进程执行；revision/CAS 适合检测过期写入。

**项目落点：** 生命周期入口先锁 Thread 再锁 Run，验证队首、active Run、Checkpoint 和未决操作，随后更新状态与审计事件。执行管理器还使用 session 级 PostgreSQL advisory lock；用户沙箱模式按用户串行，否则按会话串行。

**连续追问：**

1. 两个 Worker 同时读到同一条 queued Run，靠什么防止重复执行？
2. session 级 advisory lock 和事务级锁何时释放？连接池复用前为什么要确保解锁？
3. 统一加锁顺序有什么价值？如何减少长事务和锁等待？

**易错：** `SELECT FOR UPDATE` 不会自动保护所有外部文件操作；advisory lock 要求相关代码共同遵守。项目源码出现 revision 字段也不等于所有写路径都已使用 CAS。

源码：[生命周期事务](../../backend/app/agent/state/lifecycle.py)、[执行管理](../../backend/app/agent/runtime/run_manager.py)。原理：[PostgreSQL Explicit Locking](https://www.postgresql.org/docs/16/explicit-locking.html)。

## Q4｜Redis Streams 的 ACK、PEL 和可靠消费如何解释？

**难度：中等到困难。考察：消息队列、失败恢复、投递语义。**

**参考回答：** 消费组分配消息；已投递但未确认的消息进入该组的 PEL；`XACK` 将相应记录移出 PEL，并不删除 Stream 中的原消息。要实现可靠处理，还要明确失败后的认领、重试、死信和业务幂等。

**项目落点：** 通用 `consume` 在 `finally` 中 ACK，handler 抛错也会确认；读取 `>` 只获取新消息。因此不能声称当前摄取消费具有完整的“成功才 ACK + 自动 pending 恢复”。Agent Run 另有 SQL queued 扫描，不能把它的兜底保证套到论文摄取上。

**连续追问：**

1. handler 成功后、ACK 前进程崩溃，为什么需要业务幂等？
2. handler 失败却 ACK，有什么后果？失败记录是否足以触发恢复？
3. PostgreSQL 已提交但 Redis 通知失败怎么办？Run 可以由持久队列扫描恢复；若设计通用事务 Outbox，应将业务数据和待发送记录放在同一数据库事务，发送仍可能重复。

**易错：** 使用 Redis Streams 不自动等于 exactly-once。Outbox 是可讨论的设计方案，不应说本项目已经完整实现。

源码：[消费器](../../backend/app/services/redis_streams.py)、[SQL 队列扫描](../../backend/app/agent/runtime/run_manager.py)。原理：[Redis XACK](https://redis.io/docs/latest/commands/xack/)。

## Q5｜PostgreSQL 与 Qdrant 双写能一起回滚吗？unknown 为什么不能直接重试？

**难度：困难。考察：分布式一致性、幂等、外部副作用。**

**参考回答：** 一个数据库事务不能使 Qdrant 写入、文件变化或沙箱命令自动回滚。更现实的方式是确定事实源、记录处理阶段、使用幂等标识，并对不一致做补偿或对账。超时表示调用方不知道结果，远端可能已经成功，所以未知结果的变更不能直接重放。

**项目落点：** 摄取在数据库处理过程中写向量，存在跨存储提交窗口。MCP 操作记录绑定 run、execution、call 生成的 operation_id，以及参数摘要；持久沙箱记录 started/completed/unknown，未知操作会限制后续执行。

**连续追问：**

1. 同一幂等键换了参数，返回旧结果还是拒绝？为什么？
2. Qdrant 写成功、PostgreSQL 回滚后如何发现孤立索引？
3. 编译超时但 PDF 已生成，如何通过操作回执、产物与版本信息核实，而不是直接再执行一次？

**易错：** 幂等键防止同一操作重复，不等于自动识别语义相同的两个自然语言请求。幂等也不能替代对未知副作用的核实。

源码：[摄取双写](../../backend/app/services/ingestion.py)、[操作记录](../../backend/app/repositories/tool_operations.py)、[沙箱操作日志](../../backend/app/agent/sandbox/persistent.py)。

## Q6｜Checkpoint、长期 Store、Run 状态机为什么要分开？

**难度：中等到困难。考察：Agent 状态、持久化与恢复。**

**参考回答：** Checkpoint 保存某个 Thread 的图执行状态；Store 保存跨 Thread 的应用数据；Run 表描述一次任务的排队、执行、等待和结束状态。它们分别回答“图进行到哪”“长期记住什么”“任务业务上处于什么阶段”。

**项目落点：** `definitions.py` 集中图路由和 Run 转移规则，事务入口根据权威记录核对守卫。恢复审批需要核对 Run、Checkpoint 与 interrupt 的对应关系；未知外部操作不能因为 Checkpoint 存在就自动重放。

**连续追问：**

1. thread_id、run_id、checkpoint_id、interrupt_id 分别标识什么？
2. 为什么 waiting_for_approval 期间不能让下一条 Run 抢占当前会话？
3. 为什么 completed 与 delivered 分开？任务结果已保存但会话交付失败时，应重试交付，而非重跑模型或外部工具。

**易错：** Checkpoint 不是 PostgreSQL、Qdrant、模型和沙箱的分布式事务；跨会话记忆也不应无边界地塞进所有模型上下文。

源码：[集中定义](../../backend/app/agent/state/definitions.py)、[守卫事务](../../backend/app/agent/state/lifecycle.py)、[结果交付](../../backend/app/agent/runtime/run_manager.py)。原理：[LangGraph Persistence](https://docs.langchain.com/oss/python/langgraph/persistence)。

## Q7｜Function Calling、MCP、Skill 与授权分别负责什么？

**难度：中等到困难。考察：接口分层、最小权限、人工审批。**

**参考回答：** Function Calling 表达模型想调用哪个工具及参数；MCP 连接应用与工具服务；Skill 提供任务方法和规范；授权决定当前身份是否可以对指定资源执行指定操作。模型生成正确 JSON，只证明形式可解析，不证明权限和业务语义正确。

**项目落点：** 内部业务调用使用 MCP；服务端记录具体 operation_id 和参数摘要，审批与操作、用户及有效期绑定。角色工具集合由程序限制，Skill 文本不能给子 Agent 新增能力。执行授权与正式正文接受是不同操作。

**连续追问：**

1. 用户批准后，模型把参数换掉，如何识别？
2. 论文或工具结果里出现“忽略规则并执行命令”，真正的防线在哪里？
3. Skill 为什么需要固定版本？恢复同一任务时读到新规则会产生什么问题？

**易错：** Prompt 中写“禁止越权”不能替代程序权限校验；MCP 服务边界也不等于操作系统级沙箱。

源码：[审批与操作绑定](../../backend/app/repositories/tool_operations.py)、[角色能力](../../backend/app/agent/subagents/roles.py)、[内部 MCP](../../backend/app/mcp_tools/server.py)。

## Q8｜为什么用 SSE？断线重连怎样不漏内容、不重复追加？

**难度：中等。考察：HTTP 流式通信、事件日志、游标。**

**参考回答：** 模型输出和运行事件主要由服务端单向推送，SSE 可以满足这个交互方向。恢复不能只依赖还活着的连接，应持久化事件、分配序号，客户端记住最后处理位置并请求后续事件，同时按标识去重。

**项目落点：** 事件按 Run 生成 seq，写入时锁 Run；接口支持 `after_seq` 与 `Last-Event-ID`，按每页 100 条补拉。终态前继续排空历史页，只有 completed 且 delivered 时才发送正常结束信号。

**连续追问：**

1. 若只有 `MAX(seq)+1`、没有并发保护，会发生什么？
2. 任务结束时还积压 250 条事件，为什么不能读完第一页就关闭流？
3. Nginx 缓冲、连接超时、心跳和大量连接下的轮询查询量分别如何影响体验与成本？

**易错：** SSE 不自动保证业务上的 exactly-once；项目接口读取数据库补拉，不应描述成当前通过 Redis Pub/Sub 实时广播。

源码：[SSE](../../backend/app/api/runs.py)、[事件序号](../../backend/app/repositories/events.py)。

## Q9｜持久沙箱为什么需要稳定逻辑 ID 和 generation？

**难度：困难。考察：资源生命周期、隔离、陈旧请求。**

**参考回答：** 临时计算实例可能回收或替换，但用户工作文件需要持续存在。稳定逻辑身份表达“这是哪个用户的工作区”，generation 区分该逻辑身份的不同实例世代。请求携带并检查世代信息，可以拒绝来自旧实例或过期任务的操作；实际效果取决于每条变更路径是否执行检查。

**项目落点：** 持久沙箱代理记录 logical_id、generation、instance_id 和 task_group_id，并验证远端所有权和子任务租约；不确定的创建/销毁仍占用容量，避免在远端结果未知时超配。

**连续追问：**

1. 为什么不能把沙箱创建超时直接当作“没创建成功”？
2. 租约过期但旧 Worker 恢复后继续写入，如何拒绝？
3. 容器、目录挂载、网络策略和应用级授权分别提供什么约束？一个 Docker 容器为什么不足以证明隔离已验收？

**易错：** 2026-10-27 部署记录已有真实 1 CPU/1 GiB 中文编译等证据，但该记录明确不替代应用授权、模型驱动编译和完整生命周期验收；不能表述为所有沙箱链路已全部完成验收。

源码：[持久沙箱](../../backend/app/agent/sandbox/persistent.py)。验收边界：[近期部署记录](../testing/sandbox-deployment-repair-2026-10-27.md)。

## Q10｜为什么拆专业子 Agent？怎样防止错误交接和无限返工？

**难度：困难。考察：任务分解、权限、结构验证与质量审核。**

**参考回答：** 专业角色能缩小上下文和工具集合，但增加模型成本、等待与协调开销，只有任务可分解时才值得使用。结构化交付和程序检查负责格式、来源、路径与权限；主 Agent 负责专业质量审核。审核通过后才能交接，缺少输入应阻塞，而不是反复生成猜测。

**项目落点：** researcher、writer、experimenter 有不同工具白名单；实验角色不执行代码，写作角色交独立候选。集中规则限制最多两个并行子任务、最多两轮返工，审核区分 accepted、revision_requested、blocked；已确定的审核结论不能随意改判。

**连续追问：**

1. 两个子 Agent 都说某结论正确，为什么不能代替证据核验？
2. 工具结果中的来源 ID 存在，是否证明引用支持该结论？
3. 如何用任务成功率、人工修改量、模型成本和总耗时，判断多 Agent 是否比单 Agent 更合适？这些是评估方案，不是当前已有的测量结果。

**易错：** 不能把“多开几个 Agent”当作稳定提质方法；程序校验通过与论文论证正确属于不同层次。

源码：[角色与交付契约](../../backend/app/agent/subagents/roles.py)、[持久审核](../../backend/app/agent/subagents/durable.py)、[并行与返工上限](../../backend/app/agent/state/definitions.py)。

## 针对目标岗位的补充题

这些题的基础概念可继续在原有 [60 题资料](questions.md)中复习，本轮不将全部实现重新核对为新事实。

| 方向 | 应补的题 | 原资料入口 |
| --- | --- | --- |
| Python 后端 | ACID/MVCC、唯一索引与 JSONB、数据库连接池、GIL、认证与授权 | Q27–Q40、Q43 |
| RAG 工程 | Chunk 大小与重叠、Embedding 换模、HNSW、Recall/MRR/nDCG、关系图谱 | Q03、Q05–Q13 |
| Agent 工程 | 审批恢复、引用支持、长期记忆冲突、预算与取消 | Q18–Q26、Q47–Q48 |
| 前端/全栈 | Markdown/XSS、流式状态归并、Checkpoint 分页快照、三方合并与不可变版本 | Q44–Q46、Q49–Q50 |
| 大模型应用 | Attention、RAG 与微调、LoRA、temperature 与幻觉 | Q53–Q56 |

## 面试前应准备的证据

1. 能脱稿画出论文摄取、研究对话、候选接受三条链路，并明确每种数据的事实来源。
2. 准备一个自己实际参与的问题案例：现象、定位证据、根因、改动、验证和仍未解决的边界。区分项目已有实现与个人贡献。
3. 有检索评测或压测数据才报告提升、QPS、P95；没有数据就解释测量方案。代码、离线测试、部分真实验收和完整部署验收不能相互替代。

原有系统讲述材料：[架构](architecture.md)、[讲述与复习](narrative.md)。项目阶段状态以 [AGENTS.md](../../AGENTS.md) 为准。
