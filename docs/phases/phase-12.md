# 阶段 12 完成总结 — Orchestrator、LLM Roles 与 Memory

**完成日期**：2026-09-18

**Planner**：`docs/plans/phase-12.md`

## 阶段概述

本阶段实现了自主 Agent 的决策与执行闭环：Router 选择 `fixed`、`react`、`plan_execute` 或 `needs_clarification`，Planner 通过受控工具 Registry 生成 Plan/Step，Orchestrator 负责任务预算、状态恢复、Tool Gateway 调用、失败转 re-plan、最终 Validator 和 Memory commit。`AgentRunWorker` 在 FastAPI 启动时被绑定到 Orchestrator，原有异步 Job 生命周期保持不变。

最终答案使用 `AgentAnswer / Claim / Citation` 结构，确定性 Validator 检查 Claim 和 Citation 是否引用持久化 Evidence，LLM Judge 继续检查主张是否真正被证据支持。MemoryService 只提供加载和版本提交入口，Orchestrator 在最终 Validator 通过后提交新的 Run Memory 版本；自动研究画像变更保存在 Agent 专属的 pending suggestion 数据中，不直接覆盖旧研究画像。

## 实际实现的文件清单

| 文件 | 说明 | 与规划差异 |
|---|---|---|
| `backend/app/agent/llm.py` | 异步 OpenAI 兼容 JSON LLM 包装、LLMUsage | 未在规划中单列 |
| `backend/app/agent/router.py` | Router 解析、工具过滤和只读 fixed fallback | 无 |
| `backend/app/agent/planner.py` | Planner 输出解析、工具存在性和 args schema 校验 | 无 |
| `backend/app/agent/context.py` | LLM 上下文组装和 Evidence 字符预算裁剪 | 无 |
| `backend/app/agent/answer.py` | Answer/Claim/Citation/Usage 模型和默认 Answer Generator | 无 |
| `backend/app/agent/validator.py` | Deterministic Validator、LLM Judge 和 ValidationResult | 无 |
| `backend/app/agent/memory.py` | MemorySnapshot、MemoryChange 和版本提交 | profile 建议保留在 Agent memory pending 区 |
| `backend/app/agent/orchestrator.py` | 主状态机、预算、retry/re-plan、Approval 恢复、Memory commit | 使用结构化 JSON决策，未使用原生 Function Calling |
| `backend/app/prompts/agent.py` | Router、Planner、Judge 和 Answer Prompt | 无 |
| `backend/app/repositories/agent.py` | 增加 Run mode 更新和按 Step 查询 ToolCall | 无 |
| `backend/app/config.py` | 增加 Agent 步数、迭代、Tool、re-plan、时间和 token/cost 预算配置 | 无 |
| `backend/app/main.py` | 启动时将 Agent Worker handler 绑定到 Orchestrator | 无 |
| `backend/.env.example` | 增加 Agent 预算环境变量 | 无 |
| `backend/tests/conftest.py` | 增加 Agent Run 上下文 fixture | 无 |
| `backend/tests/test_agent_router.py` | Router 解析、工具过滤和 fallback | 无 |
| `backend/tests/test_agent_planner.py` | fixed 计划、非法工具和非法参数 | 无 |
| `backend/tests/test_agent_validator.py` | Evidence 校验和 Judge 结果合并 | 无 |
| `backend/tests/test_agent_memory.py` | Memory 版本和 pending profile suggestion | 无 |
| `backend/tests/test_agent_orchestrator.py` | 主循环、失败 re-plan、预算失败和审批恢复 | 无 |
| `docs/plans/phase-12.md` | 标记阶段完成日期 | 无 |
| `AGENTS.md` | 更新阶段 12 状态和总结入口 | 无 |

## 偏离规划的地方

- Planner 和 Answer Generator 采用 JSON 输出配合 Registry 校验，没有使用 OpenAI 原生 Function Calling。这样可以在当前阶段复用现有 OpenAI 兼容 Provider，并把工具边界继续集中在 Gateway；后续可在不改变 Plan/Step 数据结构的前提下替换为原生 tool calls。
- 自动研究画像没有写入旧 `conversation_store` 的 pending suggestion 表。阶段 10 规定新旧系统隔离，因此本阶段将 `profile.*` MemoryChange 保留在 Agent 专属 Memory 的 pending profile suggestions 区域。
- 主循环采用 Plan-first 执行。`react` 和 `plan_execute` 都通过 Planner 产出有界 Step，而不是在每轮动态调用 LLM Native Function Calling。
- 规划中的 token/cost 预算已实现接口和累计逻辑；默认 OpenAI 兼容客户端无法可靠提供价格表，因此 `cost` 默认为 0，具体 Provider 价格需要后续配置化。

## 遗留问题

| 级别 | 描述 | 责任角色 |
|---|---|---|
| P2 | 尚未接入真实模型和真实 Neo4j/Qdrant 的端到端 Agent 集成测试 | Backend |
| P2 | 默认 LLM Judge 在模型调用失败时采取 fail-closed，可能导致无模型配置环境无法产出最终答案 | Backend |
| P2 | 未实现 Native Function Calling 和多轮动态 Tool 选择；当前由 Planner 的受控步骤执行 | Backend |
| P3 | validation 失败后的 re-plan 复用已完成 Step 的 Evidence，但 `_run_with_plan` 的恢复路径还没有覆盖多次 re-plan 的完整回归矩阵 | Backend |
| P3 | Memory 的 profile pending suggestion 目前只在 Agent Memory 内保存，尚未提供用户确认和历史来源 UI | Backend / Frontend |

## 下一阶段就绪状态

阶段 13 可以在现有 Orchestrator、Gateway、Memory 和 Checkpoint 上实现 Agent REST、SSE、审批接口和前端工作台。需要特别处理 Agent Worker handler 的恢复事件，以及将 `run.waiting_approval`、`run.waiting_for_input`、ToolCall 和 Evidence 状态转换为 SSE 事件。

## 验证结果

- 后端全量回归：`122 passed, 2 skipped, 7 warnings`
  - `python -m pytest tests -q -p no:langsmith -p no:cacheprovider --disable-warnings`
- 阶段 12 定向测试：`13 passed`
  - `python -m pytest tests/test_agent_router.py tests/test_agent_planner.py tests/test_agent_validator.py tests/test_agent_memory.py tests/test_agent_orchestrator.py -q -p no:langsmith -p no:cacheprovider --disable-warnings`
- 覆盖内容：Router fallback、工具 schema 校验、Plan/Step 创建、Evidence 引用校验、LLM Judge、Memory 版本、预算失败、失败 re-plan、Approval 暂停和恢复后的继续执行。
- 未运行前端测试；本阶段没有前端代码改动。
