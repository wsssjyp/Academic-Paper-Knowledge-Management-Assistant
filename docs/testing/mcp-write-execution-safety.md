# MCP 写操作执行占用与未知结果

2026-10-21：补齐执行占用与客户端重放边界，未进行真实数据库或外部服务验收，不改变阶段完成状态。

## 状态与事务边界

- `pending → executing`：在 Thread / Run / ToolOperation 行锁内校验参数、工具名、用户审批及有效期，生成 `attempt_id` 和 `started_at`，先提交事务，再调用业务工具。操作 ID 仍由 Run、execution 和 call ID 决定。
- `executing → succeeded`：仅持有匹配 `attempt_id` 的执行者可提交结果。现有 `paper_relation_create` 的关系写入与成功记录仍在同一数据库事务中提交。
- `executing → unknown`：执行或提交发生异常时，由同一执行者尽力记录。硬宕机或数据库不可用可能留下 `executing`；它与 `unknown` 一样拒绝重复执行，并阻止 Run 自动恢复。
- `succeeded`：同参数重复请求返回持久结果。`rejected`、`failed`、`executing`、`unknown` 均不允许重新占用；执行占用没有自动到期或重置机制。

客户端在写请求失联后仅查询操作记录。只有 `succeeded` 能恢复结果；包括 `pending`、404 和 `failed/timeout` 在内的其他结果均不能触发第二次自动提交。普通请求的错误处理不能覆盖写操作状态，避免并发请求把另一个执行者的记录标成失败。

## 宕机与恢复边界

外部系统成功但本地未记成功时，本地事务无法撤销外部副作用。持久化的 `executing` 只证明操作已被占用，不证明外部是否成功。因此恢复后保持阻塞，核对外部回执或使用下游明确支持的持久幂等键查询结果；不得删除操作、换 call ID、重新审批或将状态重置为 `pending` 来自动重放。

本次没有新增外部写工具或人工对账接口。后续外部写 handler 必须经过该持久占用入口；不提供对任意外部系统的 exactly-once 保证。即使在占用提交后、调用业务之前宕机，也保守地要求核对。

## 上线与验证

新增 Alembic revision `0016_tool_execution_claim`，添加可空的 `attempt_id`、`started_at`，不重写历史记录。上线需停止旧 API/Worker/MCP 执行进程，运行迁移后统一启动新版本，避免旧服务绕过新状态限制。本轮不执行应用迁移或部署。

最小离线回归覆盖：事务提交先于业务调用、两个并发请求只调用一次业务、模拟外部成功后异常的重放拦截、遗留 executing 拦截、参数篡改、执行者校验、客户端未知结果不重试，以及现有 MCP 边界/协议回归。并发测试使用串行事务替身，不代替真实 PostgreSQL 行锁及故障验收。
