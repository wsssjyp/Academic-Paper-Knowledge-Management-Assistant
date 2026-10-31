# 阶段 18 — 内部 MCP Server 与业务工具统一接入

日期：2026-10-10
状态：进行中

实施记录：`docs/phases/phase-18.md`。代码与本地回归已落地；真实环境验收待完成，
不得将隔离测试视为真实数据库、Compose 或模型验收。

2026-10-11：已补齐真实 HTTP/数据库/向量检索/模型/SSE 验收，详情见实施记录。
本轮数据库版本为 Postgres 15.19，目标 16 与容器部署仍待验收，阶段保持进行中。

## 目标与边界

9 个业务工具必须经真实 MCP 协议发现和执行：paper_search、search_chunks、
external_paper_search、read_chunk、get_chunk_context、paper_read、list_papers、
postgres_graph_query、paper_relation_create。主 Agent 和子 Agent 禁止本地业务旁路。
request_additional_info、delegate_subagent 保留本地 Runtime 控制。

第一版仅供内部 Agent 使用，保持共享论文库。子 Agent 仅继承父允许集合的只读
工具，禁止递归委派和写入。本阶段不实现沙箱、第三方 MCP、完整队列恢复、
私有论文库或任务总预算改造。

## MCP 契约与部署

- 固定官方 SDK mcp==1.27.0，Streamable HTTP，stateless HTTP + JSON 响应。
- 独立入口和 Compose 服务 mcp-tools，内部 http://mcp-tools:8001/mcp；不发布公网端口。
- Server 复用 services/repositories，禁止初始化 Agent/Worker/checkpoint。
- 保留业务名称、参数、结果和 evidence；提供 inputSchema、outputSchema、版本及策略。
- 参数禁止额外字段；客户端与服务端均校验结果。structuredContent 与序列化文本一致。
- 参数、权限、审批、不存在、冲突、超时、服务不可用、契约错误有明确错误码。
- 结果上限 1 MiB；超限失败，不把不完整结果视为成功。
- 新增 /health/live、/health/ready；backend readiness 纳入 MCP 握手和完整契约校验。

## 身份、审批、持久化操作

- MCP_INTERNAL_SECRET 签发 5 分钟短期内部凭证，audience、根 Run、执行 ID、
  允许工具/读写范围绑定；HTTP Authorization 传递，禁止进入模型参数或日志。
- _meta 携带 operation_id、tool_call_id；Server 从数据库解析用户和 Run/Thread 归属。
- 每次执行检查状态、允许工具及审批。子执行关联父调用，ID 重试时保持稳定。
- 增加 tool_operations：稳定操作 ID、根 Run、执行 ID、call ID、用户、工具与版本、
  参数/摘要、状态、结果、业务结果 ID、错误与时间；增加 tool_approvals：操作 ID、
  参数摘要、审批人、有效期、决定与时间。审批默认 24 小时。
- 写调用暂停前持久化 pending 操作，resume 校验当前中断和逐项决定。拒绝不执行；
  过期重新审批；模型不能提供批准标志或身份。
- 关系写入和成功结果同事务，操作行锁与业务唯一约束避免重复；已有关系返回原记录，
  不覆盖元数据。同操作不同参数拒绝。
- 内部 GET /internal/tool-operations/{id} 查询结果，不暴露为模型工具。
- 响应丢失先查询，同操作 ID 恢复；未知结果明确失败，禁止盲目新建操作。
- 记录随 Run 保留，删除 Run 级联清理；凭证和内部元数据不公开。

## Runtime 与迁移

- 官方 ClientSession 管理 initialize、分页 tools/list、tools/call、连接与关闭。
- 删除 langchain-mcp-adapters 依赖和旧第三方接入路径；旧配置非空时明确报错。
- 初始化必须发现完整 9 项兼容契约；保留本地治理、人工交互和 Receipt/evidence。
- 实际执行再次检查允许工具，业务服务不可用不得回退本地。
- 读请求临时故障至多重试一次；参数、权限、审批和契约错误不重试。
- 写请求按持久化结果恢复。持续不可用明确失败，用户可受控重试。
- 事件按 Run/操作隔离，避免共享 sink 并发串写；工具超时沿用原设置，客户端略长。
- 新增 Run 接收开关与维护切换命令：暂停接收，等待运行中任务，停止 Worker 后
  中断所有旧非终态 Run，记 mcp_cutover_requires_restart；禁止旧 Run resume/retry。
- 旧历史保留。回滚先停止新执行，保留新增表与写结果，不删除操作审计。

## 实施顺序与验证

1. 持久化本计划与 AGENTS.md 阶段登记，提交规划。
2. 工具契约分离、操作/审批迁移、Server 身份与执行边界；定向测试后提交。
3. MCP 客户端、Runtime、子 Agent 和审批接入；回归测试后提交。
4. Compose、readiness、维护命令、配置和文档；验证后提交。
5. Review 最多两轮；阶段验收后记录实际结果，只有符合完成标准才更新完成状态。

测试覆盖真实 HTTP initialize/list/call；9 项结果兼容；凭证/跨 Run/隐藏工具/取消
拒绝；审批过期、拒绝、篡改和重复；并发写入、响应丢失、Server 重启；子 Agent
只读；服务故障不旁路不误报成功；事件隔离；旧任务切换；真实 Postgres/Qdrant/
Redis/Compose 集成与真实模型冒烟。模拟测试与真实环境测试分别记录，不混称通过。

## 完成标准

9 项业务工具全部经真实 MCP；服务端强制校验身份、策略和写审批；写结果持久化可
查询且安全重试；无本地业务旁路；相关测试和真实验收通过，无未解决 P0/P1，
实际实现与计划一致且阶段总结落盘。基础设施不可用时记录明确阻塞，不宣称阶段完成。
