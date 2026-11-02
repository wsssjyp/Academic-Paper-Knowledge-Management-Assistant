# 第二轮最终只读 Review

日期：2026-11-02，Asia/Shanghai。本轮为既定最多两轮 Review 的第 2 轮；不继续追加自动审查循环。

范围：核查第一轮三项修复；定向检查专业子任务恢复规则、意图任务映射、来源引用边界、预算错误传递。生产源正在真实评测中，本 Agent 未修改生产文件或既有测试，未创建真实服务。图工具不可用，使用定向源码验证；图谱覆盖率未知。新回归仅通过 stdin 在独立 Python 进程执行，无仓库文件写入。

## 第一轮发现的修复核查

1. **模型调用期间 Run deadline 分类：已修复已检查的调用边界。** 主模型与 `BudgetedContextModel` 均使用 timeout context 的 `expired()` 区分本地 Run 时间耗尽和供应商自己的 `TimeoutError`；前者转换为明确 `BudgetExceeded(time_ms)`，后者保留超时。Router 也会传播带预算 detail 的异常。
2. **最后一次 invalid handoff 用量：已修复。** `_model_node` 在解析、纠错或次数耗尽前统一记录响应 usage 和预算；已有 `response_accounted` 标记防止异常分支再计一次。主线已新增第三次无效响应仍累计 300 tokens 的回归。
3. **大型结果业务完成标记：已修复。** `_complete` 的精简 artifact 投影保留 `collaboration_outcome`，并在 Run 状态中持久化该字段。

这些结论基于源码和主线报告的定向回归，不替代真实集成结果。

## 剩余 P1：上下文压缩仍把累计 Run 预算耗尽降级为可恢复上下文错误

- 位置：`backend/app/agent/context/engine.py` 的压缩调用异常捕获（约 271 行），`backend/app/agent/context/branches.py` 的分类异常捕获（约 159 行），及 `backend/app/agent/context/integration.py` 的 `ContextRecoveryRequired` 处理（约 94 行）。
- 问题：辅助模型现在正确携带明确预算 detail，但上下文引擎的宽泛 `except Exception` 将它转换为摘要失败或保守分类。长历史仍超过输入硬限时，引擎抛出 `ContextRecoveryRequired`，Runtime 将其转为 `context_recovery` 等待；原本应终止的累计 Run 预算 detail 被丢弃。Router 的新传播分支覆盖不到这条路径。
- **无服务复现已确认：** 使用真实 `ContextEngine`、`BudgetedContextModel` 和 `RunBudget(max_iterations=0)`，注入 8 个完整轮次、每条回复 5,000 字符并执行 `prepare(manual=True)`。模型替身如果被调用就抛断言。结果未调用模型，而是抛出 `ContextRecoveryRequired`，其 `recoverable_error.reason` 和 `summary_error` 均为 `AuxiliaryBudgetExceeded`，提示用户“可重试上下文整理”；分类后的 `budget=null`。
- 业务影响：上下文管理开启时，累计 Run 额度耗尽仍可能显示“重试整理”并等待用户操作，不能稳定呈现预算终止原因；此问题在原有短问答/路由预算回归中不会出现。
- 建议修复方向：上下文分类、摘要处理对携带 `detail.budget` 的异常原样传播，或在成功保存整理状态后由 Runtime 显式执行累计预算检查并终止；必须保留已完成摘要/覆盖信息及用量。普通摘要结构错误和供应商暂时失败继续使用现有保守恢复机制。
- 必要回归：长上下文摘要调用前额度已耗尽、摘要调用中 Run deadline 到期、分类阶段耗尽额度；确认最终 Run/SSE 为明确预算停止而非 `waiting_for_input/context_recovery`，且无后续模型调用。恢复用例同时验证成功完成的摘要批次不会丢失。
- 精确传递路径：`branches.py:159` 捕获后转 uncertain，`162` 以 provider_called 标记提前 break；`engine.py:271` 捕获后设 summary_error，`276–279` 记录用量，`283` 退出批次，`285` finish 因 `185–186` 的硬预算判断调用 `_pause`，最终 `309` 抛 `ContextRecoveryRequired`；`integration.py:94` 将它变为 recoverable_error，集中路由优先进入 context_recovery。
- 修复边界：只传播携带 `detail.budget` 的累计 Run 预算异常。JSON/TaskRecord 校验失败、来源覆盖/引用不匹配、实际压缩不足、供应商独立超时或连接故障仍应保留既有 uncertain/summary_error 及必要的上下文恢复。引擎内部状态为深拷贝；后批停止时简单重抛会丢弃同次 prepare 里前批成功的摘要与用量，因此需要附带并持久化部分准备状态，或先提交准备状态再由下一节点预算守卫终止。

这是本轮最终报告中的剩余 P1，不能据现有定向测试全部通过宣称预算分支完整修复。本 Agent 不修改生产源或启动下一轮修复/Review。

## 扩展检查结论与边界

- 替代任务必须引用同用户、项目、角色、意图修订及任务集合的已 blocked 尝试；不能替代 active/unknown/needs_input，可能有未知写操作的失败尝试保守拒绝。替代链与质量返工合计上限在集中定义中计算，数据库入队在 parent row lock 下重新校验，不能仅凭执行器预检查绕过。
- 同一角色对应多个意图任务时要求明确 `intent_task_ids`；服务端校验任务存在且角色匹配，论文检索缺必要工具在入队前拒绝。工具集合继续与角色、父任务可委派能力和禁止动作取交集，没有发现新增授权扩大路径。
- 旧记录允许仅在唯一匹配角色时补充业务覆盖判断，不把一个已接受成果视为完成同角色的所有独立任务；blocked 与 accepted 的业务结果区分保留。
- 来源 canonical 解析只从当前可用投影构建映射；歧义裸 ID、失效前缀及跨域重新解释均拒绝。旧决定归一采用深拷贝，来源失效后不再投影。本 Agent 是该 Router 修改作者，因此这部分属于有界自检，不能代替独立安全审计。
- 未发现第二项有充分证据的新 P0/P1。数据库真实并发、恢复故障、模型专业质量和 18 次真实完成率由主线独立证据决定，不能从本报告外推。
