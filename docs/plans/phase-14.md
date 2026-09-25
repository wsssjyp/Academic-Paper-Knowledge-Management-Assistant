# 阶段 14 规划 — Native Function Calling

**日期**：2026-09-19
**Planner**：Codex（主 agent）
**状态**：已完成（2026-09-19）

## 前置条件

- 阶段 10 至阶段 13 已完成。
- `ToolRegistry`、`ToolGateway`、`AgentOrchestrator`、`AgentStore` 和 SSE 已可用。
- LLM 使用 OpenAI 兼容接口，默认 DeepSeek。

## 本阶段目标

在执行层引入 DeepSeek/OpenAI 原生 Function Calling，让模型在 Step 允许的工具集中动态发起 Tool Call，并由 Gateway 统一执行、确认、幂等和审计。Router、Planner、Validator 和 Answer Generator 保持 JSON 决策角色。

## 范围

- 只改造执行循环。
- 不复用 LLM 输出的 JSON action。
- 不引入独立模型配置。
- v1 不支持 token streaming。
- 多 Tool Call 顺序执行。

## LLM 协议

```text
tool_choice = "auto"
tools = ToolRegistry.openai_tools(allowed_tools)
messages = system + user context + assistant.tool_calls + role=tool
```

终止规则：

```text
message.tool_calls 非空
  -> Gateway 执行
  -> role=tool 回填
  -> 继续

message.tool_calls 为空且 finish_reason == stop
  -> Step 完成
```

## 数据模型

`Step`：

```text
tool_name           -> 可空，Planner 默认建议
allowed_tools_json  -> 当前 Step 有效工具集
```

新增 append-only `agent_messages`：

```text
run_id
step_id
seq
role: system | user | assistant | tool
content
tool_calls_json
tool_call_id
tool_name
created_at
```

Checkpoint 只保存预算和状态，不复制完整消息历史。

## 动态 Tool Call 身份

```text
action_id =
  hash(step.action_id + tool_name + canonical_args)

idempotency_key =
  ToolCallRepository.build_idempotency_key(
    tool_name,
    action_id,
    canonical_args,
  )
```

`run_id` 不参与业务幂等。

## Gateway 结果处理

```text
SUCCEEDED
  -> 回填 tool result，继续循环

FAILED
  -> 回填 tool error，允许模型调整后重试

AWAITING_APPROVAL / PENDING / EXECUTING
  -> StepExecutionStatus.WAITING_APPROVAL
  -> Run 等待用户决策

UNKNOWN
  -> StepExecutionStatus.WAITING_FOR_INPUT
  -> Run 等待恢复或人工处理
```

非法工具或非法 arguments 不执行，回填失败 Tool Call 消息，并在剩余 iteration 内允许模型修正。

## 文件变更

| 文件 | 变更 |
|---|---|
| `backend/app/agent/llm.py` | 新增 `ToolCallingLLM`、`OpenAIToolCallingLLM`、`LLMToolCall` |
| `backend/app/agent/tool_calling.py` | 新增 `AgentStepExecutor`、`StepExecutionOutcome` |
| `backend/app/agent/tools/registry.py` | 新增 `openai_tools()` |
| `backend/app/agent/gateway.py` | `execute()` 支持动态 `action_id` |
| `backend/app/models/agent.py` | `Step` 字段调整，新增 `AgentMessageRecord` |
| `backend/app/repositories/agent.py` | 新增 `agent_messages` Repository 和迁移 |
| `backend/app/agent/orchestrator.py` | 接入 `AgentStepExecutor` |
| `backend/app/config.py` | 新增 `agent_use_function_calling` |
| `backend/app/prompts/agent.py` | 新增执行器 system prompt |

## 验证标准

- Tool Registry 能生成 DeepSeek `tools` 格式。
- `OpenAIToolCallingLLM` 能解析 `tool_calls` 和 `finish_reason`。
- `AgentStepExecutor` 可以完成多轮 Tool Call 循环。
- 非法工具和非法 arguments 会回填失败消息。
- `agent_messages` 保持 append-only。
- 旧 Orchestrator 测试继续通过。

## 不涉及内容

- 不改 Router、Planner、Validator、Answer 的 JSON 决策协议。
- 不实现 streaming tool calls。
- 不改前端。
- 不新增独立 Function Calling 模型配置。
