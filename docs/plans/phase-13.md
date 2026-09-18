# 阶段 13 规划 — Agent API、SSE 与前端工作台

**日期**：2026-09-17
**Planner**：Codex（主 agent）
**状态**：已完成（2026-09-18）

## 前置条件

- 阶段 10、11、12 完成。
- Agent 主状态机、Tool Gateway、Validator 和 Memory 已可运行。
- 旧推荐工作台继续可用。

## 本阶段目标

提供面向前端的新 Agent API、SSE 实时事件流和 Agent 工作台。新旧系统并行，旧系统保持兼容。

## API 契约

```text
POST /api/agent/runs
GET  /api/agent/runs/{run_id}
POST /api/agent/runs/{run_id}/resume
POST /api/agent/runs/{run_id}/cancel
POST /api/agent/runs/{run_id}/retry
POST /api/agent/runs/{run_id}/approvals/{approval_id}
GET  /api/agent/runs/{run_id}/events
```

必要时新增：

```text
GET /api/agent/conversations
POST /api/agent/conversations
GET /api/agent/conversations/{conversation_id}
```

## SSE 事件流

```text
GET /api/agent/runs/{run_id}/events
支持 Last-Event-ID
```

事件类型：

```text
run.created
plan.created
step.started
tool_call.started
approval_required
tool_call.succeeded
tool_call.failed
tool_call.unknown
validator.failed
plan.replanned
run.waiting_approval
run.waiting_for_input
run.paused
run.succeeded
run.failed
run.cancelled
```

事件表 append-only，SSE 只是实时传输层。前端漏事件后通过 `GET events?after_seq=...` 补拉。

## 前端 Agent 工作台

新增 Agent 工作台，先与旧推荐工作台并行。

核心视图：

```text
会话列表
Run 状态和进度
Plan / Step / ToolCall 时间线
Approval 确认弹窗
Evidence / Claim / Citation 展示
错误、Retry、Resume、Cancel
```

前端状态由 SSE 实时更新，并以 REST 当前状态作为恢复来源。

## 兼容策略

```text
旧 /api/recommendation-*
  -> 保持只读/兼容，不继续扩展

新 /api/agent/*
  -> 作为未来主链路
```

新 Conversation 可保存：

```text
legacy_thread_id nullable
```

但核心 Agent 表和旧推荐表不共享。

## 后端任务

| 文件/目录 | 任务 |
|---|---|
| `backend/app/routers/agent.py` | 新 Agent REST 路由 |
| `backend/app/services/agent_events.py` | SSE 事件流和 Last-Event-ID 续传 |
| `backend/app/main.py` | 注册新路由 |
| `backend/tests/test_agent_api.py` | 覆盖 Run、Resume、Retry、Cancel、Approval |
| `backend/tests/test_agent_sse.py` | 覆盖事件顺序和断线续传 |

## 前端任务

| 文件/目录 | 任务 |
|---|---|
| `frontend/src/services/agentApi.ts` | Agent REST 和 SSE 客户端 |
| `frontend/src/types.ts` | 新 Agent 类型 |
| `frontend/src/components/AgentWorkspace.tsx` | Agent 工作台 |
| `frontend/src/components/AgentRunTimeline.tsx` | Plan/Step/ToolCall 时间线 |
| `frontend/src/components/ApprovalDialog.tsx` | 工具审批确认 |
| `frontend/src/components/EvidencePanel.tsx` | Evidence/Claim/Citation 展示 |
| `frontend/src/components/MainNav.tsx` | 增加 Agent 工作区入口 |
| `frontend/e2e/agent.spec.ts` | Agent E2E |

## 实现顺序

1. 实现 Agent REST API。
2. 实现 SSE 事件流和补拉接口。
3. 实现前端 Agent 工作台。
4. 接入 Approval、Retry、Resume、Cancel。
5. 完成 E2E 和旧系统兼容验证。

## 验证标准

- 新 Agent API 可以创建、查询、取消、重试和恢复 Run。
- Approval 确认通过后恢复原 Run。
- SSE 支持 `Last-Event-ID` 断线续传。
- 前端可展示 Plan、Step、ToolCall、Evidence 和 Approval。
- 旧推荐工作台不受影响。
- `npm run build` 和相关 Playwright 测试通过。
- 无未解决 P0/P1。

## 不涉及内容

- 不删除旧推荐 API 和旧页面。
- 不迁移旧 SQLite 数据到新 Agent 表。
- 不实现多用户、登录和 RBAC。
- 不引入独立 Worker、PostgreSQL 或 Redis。

## 阶段完成条件

1. Agent API、SSE 和前端工作台可用。
2. 新旧系统并行且互不影响。
3. 审批、恢复、重试和取消流程可用。
4. 完成 `docs/phases/phase-13.md` 阶段总结。
