# 阶段 14 完成总结 — Native Function Calling

**完成日期**：2026-09-19

**Planner**：[阶段 14 规划](../plans/phase-14.md)

## 阶段概述

本阶段在执行层补齐了 DeepSeek/OpenAI 原生 Function Calling。新增 `ToolCallingLLM` 协议和 `OpenAIToolCallingLLM` 实现，新增 `AgentStepExecutor` 负责单个 Step 内的 Tool Call 循环，Tool Registry 可以直接生成 OpenAI 工具定义，Tool Gateway 支持动态 `action_id`。同时新增 append-only `agent_messages` 表保存 Function Calling 对话，支持暂停、恢复和审计。

## 实际实现的文件清单

| 文件 | 说明 | 与规划差异 |
|---|---|---|
| `backend/app/agent/llm.py` | 新增 `ToolCallingLLM`、`OpenAIToolCallingLLM`、`LLMToolCall`、`ToolCallingResult` | 无 |
| `backend/app/agent/tool_calling.py` | 新增 `AgentStepExecutor`、`StepExecutionStatus`、`StepExecutionOutcome` | 无 |
| `backend/app/agent/tools/registry.py` | 新增 `openai_tools()`，补齐 required 参数 | 无 |
| `backend/app/agent/gateway.py` | `execute()` 支持动态 `action_id` | 无 |
| `backend/app/models/agent.py` | `Step.tool_name` 可空，新增 `allowed_tools_json`、`AgentMessageRecord` | 无 |
| `backend/app/repositories/agent.py` | 新增 `agent_messages` 表、Repository 和旧库字段迁移 | 无 |
| `backend/app/agent/orchestrator.py` | 接入 `AgentStepExecutor`，保留兼容路径 | 无 |
| `backend/app/config.py` | 新增 `agent_use_function_calling` | 无 |
| `backend/app/prompts/agent.py` | 新增 `EXECUTOR_SYSTEM` | 无 |
| `backend/tests/test_agent_tool_calling.py` | 新增 Function Calling 单元和集成测试 | 无 |
| `backend/tests/test_agent_repository.py` | 增加 `agent_messages` append-only 测试 | 无 |

## 偏离规划的地方

- 实际保留了旧的非 Function Calling 直接执行路径。`AgentOrchestrator(use_function_calling=False)` 用于现有测试和兼容；生产单例默认读取 `settings.agent_use_function_calling=True`。
- 动态 `action_id` 由 `AgentStepExecutor` 计算，而不是 Planner 预先分配，因为 Tool Call 是模型运行时才产生的。
- `Step.tool_name` 保留为 Planner 建议，`allowed_tools_json` 继承 Route 的有效工具集。

## 遗留问题

| 级别 | 描述 | 责任角色 |
|---|---|---|
| P2 | 未实现流式 Function Calling，当前为非流式 | Backend |
| P2 | Function Calling 错误路径主要记录为 ToolCall/Event，尚未在前端做专项展示 | Frontend |
| P3 | DeepSeek 真实 API 测试未纳入默认测试集 | Backend |

## 下一阶段就绪状态

后续可以继续做流式 Tool Call 输出、真实 DeepSeek integration 测试和前端 Tool Call 时间线的增强展示。当前 Function Calling 执行链已经可用。

## 验证结果

- 后端全量测试通过：`135 passed, 2 skipped`。
- 新增 Function Calling 测试通过。
- 未运行前端构建，因为本次未修改前端代码。
