# 阶段 12 规划 — Orchestrator、LLM Roles 与 Memory

**日期**：2026-09-17
**Planner**：Codex（主 agent）
**状态**：已完成（2026-09-18）

## 前置条件

- 阶段 10 完成，Agent 状态与持久化可用。
- 阶段 11 完成，Tool Registry、Policy、Gateway 可用。

## 本阶段目标

实现 Agent 的决策层和执行层：Router、Planner、Orchestrator、Validator、MemoryService 和完整状态机。本阶段完成后，Agent 可以端到端运行，但前端仍可使用临时调试接口或现有测试。

## Router

Router 是轻量 LLM 分类器，只提供建议：

```json
{
  "mode": "fixed | react | plan_execute | needs_clarification",
  "complexity": "simple | normal | complex",
  "reason": "...",
  "max_steps": 3,
  "allowed_tools": ["paper_read", "qdrant_hybrid_search"]
}
```

最终模式由 Orchestrator 根据 Policy 决定：

```text
final_max_steps = min(router_suggestion, policy_max)
effective_tools = router_tools ∩ mode_tools ∩ permission
```

Router 失败时回退：

```text
mode = fixed
仅只读工具
禁止副作用
```

## Planner

Planner 输出：

```json
{
  "mode": "plan_execute",
  "summary": "...",
  "steps": [
    {
      "step_id": "step_1",
      "tool_name": "qdrant_hybrid_search",
      "args": {},
      "dependencies": [],
      "reason": "..."
    }
  ],
  "expected_outcome": "...",
  "estimated_steps": 4
}
```

Orchestrator 补全：

```text
plan_id
plan_version
action_id
expected_output_schema
requires_approval
```

Planner 不生成 `action_id`、不决定 `requires_approval`、不输出 JSON Schema。

## Orchestrator

主循环：

```text
while Run 未结束:
  1. 恢复 Checkpoint
  2. 检查 max_steps / max_iterations / timeout / token / cost
  3. 根据 mode 创建或恢复 Plan
  4. 获取当前 Step
  5. 调用 LLM + Native Function Calling
  6. tool_call -> Tool Gateway -> ToolCall / Evidence / Event / Checkpoint
  7. final response -> Validator
  8. Step 完成后 checkpoint 并进入下一 Step
  9. 所有 Step 完成 -> Final Validator -> Memory Commit -> SUCCEEDED
```

关键规则：

- LLM 输出 final 不等于 Step 成功，必须过 Validator。
- `max_iterations` 和 `max_tool_calls` 分开。
- ToolCall、Approval、Step、Plan 变化后保存 Checkpoint。
- Step 失败按 `retry -> re-plan -> WAITING_FOR_INPUT` 推进。

## Validator

```text
Deterministic Validator:
  JSON/Pydantic schema
  tool 输出 schema
  paper_id / evidence 引用存在性
  required fields

LLM Judge:
  claim 是否有 evidence 支撑
  是否把 memory 当作事实
  来源是否冲突
  是否存在无引用推断
```

Judge 输出：

```json
{
  "passed": false,
  "issues": [
    {
      "type": "UNSUPPORTED_CLAIM",
      "claim": "...",
      "evidence_ids": []
    }
  ],
  "conflicts": [],
  "confidence": 0.92
}
```

Validator 只读已持久化 Evidence，不调用普通业务 Tool。

## Re-plan

触发：LLM Judge 失败且 Step retry 已耗尽。

输入：

```text
原始用户意图
当前 Plan
失败 Step
相关 ToolCall attempts
Validator issues
当前 Checkpoint
相关 Evidence refs
剩余 iterations / tokens / cost / time
```

输出：

```text
Plan v2
replan_reason
changed_steps
action_id lineage
```

规则：

- 已成功且 Evidence 仍有效的 Step 锁住不重跑。
- 失败 Step 可修改 args、替换工具或拆分。
- 业务动作不变则复用 action_id。
- 不原地修改 Plan v1，创建 Plan v2。
- `max_replans = 1`。

## Memory

Memory 是 Orchestrator 受控能力，不是普通 Tool。

```text
Run 开始：
  MemoryService.load()
  -> memory_snapshot + memory_version
  -> Agent 只读

Run 执行期间：
  Agent 可读，不可写

Run 结束且 Validator 通过：
  Orchestrator 汇总 memory_changes
  MemoryService.commit(new_version)
```

MemoryChange：

```text
memory_key
operation: ADD | UPDATE | DELETE
value
source_refs
step_id
evidence_ids
confidence
```

自动研究画像继续进入 pending suggestion，不直接覆盖用户画像。

## LLM 上下文

每次 LLM call 注入：

```text
System / Policy
User Goal
Memory Snapshot
当前 Plan / Step
Allowed Tools
当前 Step 相关 Tool Results / Evidence
Validator Feedback
剩余预算
```

Evidence 只注入当前 Step 相关内容；历史已完成 Step 用摘要。

## 预算执行

在 LLM call、Tool call、Step 开始前检查：

```text
deadline = run.started_at + max_time_ms
remaining_steps
remaining_tokens
remaining_cost
```

超限：

```text
Run=FAILED
failure_code=BUDGET_EXCEEDED
```

超预算不自动 retry 或 re-plan。

## 最终 Answer

```json
{
  "run_id": "run_1",
  "status": "succeeded",
  "mode": "plan_execute",
  "answer": "Markdown 或结构化中文回答",
  "claims": [
    {
      "claim_id": "claim_1",
      "claim": "...",
      "evidence_ids": ["ev_1"],
      "confidence": 0.92
    }
  ],
  "citations": [
    {"evidence_id": "ev_1"}
  ],
  "suggested_actions": [],
  "memory_changes_refs": [],
  "usage": {
    "tokens": 1200,
    "cost": 0.002,
    "elapsed_ms": 8000
  }
}
```

## 错误与状态码

Control / State Signal：

```text
WAITING_FOR_INPUT
APPROVAL_REQUIRED
APPROVAL_REJECTED
CANCELLED
```

Failure Code：

```text
INPUT_INVALID
TOOL_NOT_FOUND
PERMISSION_DENIED
TOOL_TIMEOUT
TOOL_EXECUTION_ERROR
VALIDATION_FAILED
BUDGET_EXCEEDED
RECOVERY_REQUIRED
INTERNAL_ERROR
```

## 后端任务

| 文件/目录 | 任务 |
|---|---|
| `backend/app/agent/router.py` | Router LLM 和保守回退 |
| `backend/app/agent/planner.py` | Planner 输出解析和 Plan/Step 创建 |
| `backend/app/agent/orchestrator.py` | 主状态机、Checkpoint、Retry/Resume/Re-plan |
| `backend/app/agent/validator.py` | 确定性 Validator + LLM Judge |
| `backend/app/agent/memory.py` | Memory Snapshot、MemoryChange、版本提交 |
| `backend/app/agent/context.py` | LLM 上下文组装和裁剪 |
| `backend/app/agent/answer.py` | Answer/Claim/Citation 结构 |
| `backend/app/prompts/agent.py` | Router、Planner、Validator、主 Agent prompt |
| `backend/tests/test_agent_router.py` | 覆盖 Router 解析和回退 |
| `backend/tests/test_agent_planner.py` | 覆盖 Plan/Step/args 校验 |
| `backend/tests/test_agent_orchestrator.py` | 覆盖主循环、retry、re-plan、budget |
| `backend/tests/test_agent_validator.py` | 覆盖 Deterministic 和 Judge |
| `backend/tests/test_agent_memory.py` | 覆盖版本化提交和只读边界 |

## 实现顺序

1. 实现 LLM Context 组装。
2. 实现 Router 和 Planner。
3. 实现主 Orchestrator 状态机。
4. 接入 Tool Gateway 和 Checkpoint。
5. 实现 Validator 和 Re-plan。
6. 实现 Memory Snapshot 和版本提交。
7. 从 Step 1 起同步编写测试。

## 验证标准

- Simple、Normal、Complex 三类任务可按状态机完成。
- Router 失败回退到 fixed + 只读工具。
- Planner 参数非法时被 Tool Registry 拦截。
- ToolCall、Approval、Step、Plan 变化后 Checkpoint 可恢复。
- Step 失败按 retry -> re-plan -> WAITING_FOR_INPUT 推进。
- 超预算直接 FAILED，不自动 retry/re-plan。
- Memory 只能由 Orchestrator 提交，Agent 不可直接写。
- Answer 的 claims/citations 指向 Evidence。
- 相关 pytest 通过。

## 不涉及内容

- 不实现最终前端 Agent 工作台。
- 不开放未注册工具。
- 不实现多用户和 RBAC。

## 阶段完成条件

1. Router、Planner、Orchestrator、Validator、MemoryService 可用。
2. 主状态机和异常恢复语义通过测试。
3. Answer/Claim/Evidence 闭环成立。
4. 完成 `docs/phases/phase-12.md` 阶段总结。
