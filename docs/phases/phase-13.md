# 阶段 13 完成总结 — Agent API、SSE 与前端工作台

**完成日期**：2026-09-18

**Planner**：`docs/plans/phase-13.md`

## 阶段概述

本阶段完成了自主 Agent 的面向前端链路。后端新增 `/api/agent` REST API、Approval 决策、Run Resume/Retry/Cancel、append-only Event SSE，以及对话列表接口；原 `/api/recommendation-*` 和推荐工作台保持可用。

前端新增 Agent 工作区，可选择会话、创建 Run、查看 Plan/Step/ToolCall 时间线、处理 Approval、查看 Evidence/Claim/Citation，并在 SSE 事件到达时从 REST 当前状态刷新工作台。SSE 通过事件序号支持历史补拉，`Last-Event-ID` 和 `after_seq` 都可以作为断线恢复位置。

## 实际实现的文件清单

| 文件 | 说明 | 与规划差异 |
|---|---|---|
| `backend/app/routers/agent.py` | 新增 Conversation、Run、Resume、Retry、Cancel、Approval 和 Event API | 无 |
| `backend/app/models/agent_api.py` | Agent API 请求和聚合响应模型 | 规划未单列 |
| `backend/app/services/agent_events.py` | SSE 格式化、事件序号恢复和终止状态跟随 | 无 |
| `backend/app/services/agent_worker.py` | 增加已有 Run 的恢复队列路径 | 规划外补全 |
| `backend/app/main.py` | 注册 Agent Router | 无 |
| `backend/tests/test_agent_api.py` | 覆盖创建、查询、取消、retry、resume 和 approval | 无 |
| `backend/tests/test_agent_sse.py` | 覆盖事件顺序、补拉和 Last-Event-ID | 无 |
| `frontend/src/services/agentApi.ts` | REST 与 EventSource 客户端 | 无 |
| `frontend/src/types.ts` | Agent API、时间线、证据和事件类型 | 无 |
| `frontend/src/components/AgentWorkspace.tsx` | Agent 工作台主视图 | 无 |
| `frontend/src/components/AgentRunTimeline.tsx` | Plan、Step、ToolCall 时间线 | 无 |
| `frontend/src/components/ApprovalDialog.tsx` | Approval 确认弹窗 | 无 |
| `frontend/src/components/EvidencePanel.tsx` | Evidence、Claim、Citation 展示 | 无 |
| `frontend/src/components/MainNav.tsx` | 增加 Agent 入口 | 无 |
| `frontend/src/components/TopBar.tsx` | 增加 Agent 标题 | 无 |
| `frontend/src/App.tsx` | 注册 Agent 工作区 | 无 |
| `frontend/e2e/agent.spec.ts` | 覆盖 Agent 导航、Run 展示和 Approval 恢复 | 无 |
| `docs/plans/phase-13.md` | 标记阶段完成日期 | 无 |
| `AGENTS.md` | 更新阶段 13 状态和总结入口 | 无 |

## 偏离规划的地方

- Agent 前端没有对 SSE 做增量状态合并，而是以 SSE 为“有新状态”的通知，随后调用 REST `GET /api/agent/runs/{run_id}` 刷新当前状态。这样 REST 始终是最终事实源，代价是事件密集时会产生较多读取。
- 审批通过后的副作用工具调用目前在 Approval API 请求内等待 Gateway 执行完成，再入队恢复 Orchestrator。阶段 13 保持了这个实现以保证状态顺序，但长耗时工具会占用该 HTTP 请求，后续可改为 Worker 内的审批恢复任务。
- `Retry` 对终态失败 Run 创建新 Job/Run，复用原 root turn；对 `WAITING_FOR_INPUT` Run 则直接重新入队恢复。
- SSE 由前端使用查询参数 `after_seq` 恢复，后端同时支持 `Last-Event-ID` Header。浏览器原生 EventSource 不便于注入自定义 Header，因此 E2E 使用查询参数路径。

## 遗留问题

| 级别 | 描述 | 责任角色 |
|---|---|---|
| P2 | Approval 通过后的工具执行仍在 HTTP 请求内等待，长耗时副作用工具会占用连接 | Backend |
| P2 | SSE 没有心跳事件和按连接限流，长时间等待审批的连接需要后续治理 | Backend |
| P2 | 前端事件到达后通过 REST 全量刷新，SSE 高频时可能产生额外请求 | Frontend |
| P3 | 尚未提供 Agent Conversation 重命名、删除和旧推荐 thread 迁移操作 | Backend / Frontend |
| P3 | Agent E2E 使用 API mock，尚未以真实 LLM + Neo4j + Qdrant 完成后端联调 | Backend / Frontend |

## 下一阶段就绪状态

Agent v1 已经从持久化、工具层、状态机到 API/SSE/前端工作台形成完整闭环。后续工作可以转向生产化治理：SSE 心跳与恢复、审批 Worker 化、真实外部服务集成测试、权限和预算可观测性。

## 验证结果

- 后端全量回归：`125 passed, 2 skipped, 7 warnings`
  - `python -m pytest tests -q -p no:langsmith -p no:cacheprovider --disable-warnings`
- 后端 Agent API/SSE 定向测试：`3 passed`
  - `python -m pytest tests/test_agent_api.py tests/test_agent_sse.py -q -p no:langsmith -p no:cacheprovider --disable-warnings`
- 前端构建：`npm run build` 通过
- 前端完整 Playwright：`10 passed`
  - `npx playwright test --workers=1 --reporter=list`
- Agent E2E 覆盖工作区导航、Run/Plan/Step/ToolCall 时间线、Evidence 展示和 Approval 恢复。
