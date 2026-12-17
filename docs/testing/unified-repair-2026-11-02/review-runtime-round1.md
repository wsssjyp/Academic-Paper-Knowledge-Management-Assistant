# Runtime 第一轮只读 Review

日期：2026-11-02，Asia/Shanghai。范围：工具缓存语义、Run 预算、子任务交付格式修正、状态同步、业务完成标记、Run 失败状态/SSE 和前端预算表达。未重复审查本 Agent 自己实现的 Router。

采用定向源码验证；本会话没有可调用的 codebase-memory 图工具，图谱代次与覆盖率未知。未修改业务文件、未调用真实模型或应用数据。发现基于本轮读取时的工作区，主线可能正在同步修复。

## 发现

### P1：调用期间耗尽 Run 时间仍变成供应商超时，而非预算终止

- 位置：`backend/app/agent/runtime/core.py` 的 `_model_node`，`asyncio.timeout(seconds)`；`backend/app/agent/context/integration.py` 的 `BudgetedContextModel.ainvoke`。
- 前置 `budget.check()` 和 `seconds <= 0` 已转换成明确预算错误，但模型调用本身超过剩余 Run 时间时，Python 抛出的 `TimeoutError` 未转换。`classify()` 将其标为 `timeout / transient / retryable=true / outcome=unknown`，且 `budget=null`。Router 也会将此情形转换成识别恢复，而非传播预算停止。
- 受控验证：令 `RunBudget(max_time_ms=10)`，辅助模型等待 100ms，实际结果为 `TimeoutError`，错误码 `timeout`，下一步 `wait`，不是 `time_ms_budget_exhausted`。
- 影响：长请求最常见的时间预算耗尽路径仍显示错误恢复建议，违反本次预算终止契约；调用前边界测试无法覆盖。
- 建议：保留本地 timeout context，利用其 `expired()` 区分本地 Run deadline 与模型内部独立 TimeoutError。本地 Run deadline 到期转换为 `BudgetExceeded("time_ms", ...)`；供应商独立超时保留原分类。不要把可能已执行写入的工具超时泛化为安全重试。
- 必要回归：主模型、辅助模型分别覆盖调用期间 Run deadline 到期与供应商独立超时；确认前者携带预算且不进入 intent recovery，后者仍是依赖超时。

### P2：handoff 纠错次数耗尽时漏计最后一次已返回响应

- 位置：`backend/app/agent/runtime/core.py` 的 `_model_node`，`corrections > COLLABORATION_MAX_CORRECTIONS` 分支位于 `budget.add_tokens()` 之前。
- 受控验证：实际运行现有子图和 ScriptedModel，连续三个无效 writer handoff，各带 100 个已知 token；抛出 `Specialist handoff format correction limit reached` 后，`governance.budget.tokens=200`，`context.usage` 仅两条。实际已知响应量为 300。此验证关闭 context management，未使用真实模型。
- 影响：失败路径的成本和预算证据少算最后一次已收费调用。上下文管理关闭时，这一次也没有 usage 事件可供汇总补回。
- 建议：所有已返回模型响应统一先记录 usage 和预算，再进入交付解析、格式纠错或次数耗尽分支；避免同一次调用在异常分支和普通分支重复计数。
- 必要回归：三次各 100 token 的无效 handoff 应累计 300；最后一次导致 token 预算耗尽时，应保留该调用 usage 和明确预算错误。分别覆盖 context management 开/关。

### P2：大型结果外置时丢失新增业务完成标记

- 位置：`backend/app/agent/runtime/run_manager.py` 的 `_complete`，`len(serialized) > artifact_inline_max_chars` 时重建精简 `output` 的分支。
- 新增 `final_answer.collaboration_outcome` 在普通结果中保留，但该精简投影只保留 summary、artifact_id、artifacts、candidate_versions、missing_facts，没有保留此字段；默认阈值为 12,000 字符。
- 影响：相同业务结果会因长度不同而在 Run API 中有或没有 `goal_completed`，消费者和评测无法始终直接区分“成功完成”和“只交付阻塞说明”。完整 artifact 虽包含原数据，不能替代稳定的 API 结果标记。
- 建议：精简 output 和必要 Run 状态投影保留 `collaboration_outcome`；不要依赖解析中文摘要来判断业务完成。
- 必要回归：将阈值设置为很小值，分别完成 accepted 与 blocked 专业任务；外置后 API 仍保留正确的 `goal_completed`，刷新/交付恢复不改变该值。

## 其余检查结论

- `cache_results=None` 默认兼容原 `idempotent` 缓存行为，三个动态子任务控制工具显式关闭缓存；查询结果会同步主图子任务视图。
- `BudgetExceeded` 默认不可重试，包含维度、上限和已观测用量；普通回答在已返回响应后超限时会撤销流式答案，并将预算快照附到异常，RunManager 保存状态和发送失败事件。
- `collaboration_outcome` 区分 accepted 与 blocked；必要角色只被 blocked 不能产生 `goal_completed=true`，也保留了旧记录唯一角色映射的保守兼容。
- 本轮未发现新的权限绕过或自动重放未知写操作证据。这是有界源码检查结论，不是完整安全审计；真实故障恢复、数据库并发和供应商行为仍需主线后续验证。

本轮计为第 1 轮 Review；不因新发现追加无限审查循环。
