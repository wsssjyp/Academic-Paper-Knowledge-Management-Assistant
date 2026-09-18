# 阶段 11 完成总结 — Tool Registry、Policy 与 Gateway

**完成日期**：2026-09-18

**Planner**：`docs/plans/phase-11.md`

## 阶段概述

本阶段实现了自主 Agent 的统一工具层。所有工具通过代码定义 Metadata 和 Pydantic `args_model`，Registry 动态生成 JSON Schema；Gateway 统一负责参数校验、Policy 范围判断、确认流程、幂等检查、超时重试、进程内限流、状态持久化、审计事件、Checkpoint 和 Evidence 落库。

第一版注册了 `paper_read`、`qdrant_hybrid_search`、`neo4j_subgraph_query`、`neo4j_research_context`、`list_papers` 和需要审批的 `create_graph_relation`。只读工具默认自动执行，`create_graph_relation` 必须生成 `AWAITING_APPROVAL` ToolCall、pending Approval，并在用户批准后才调用 Neo4j。外部工具调用始终位于 SQLite 状态提交之后，避免把网络或 LLM 调用包进数据库事务。

## 实际实现的文件清单

| 文件 | 说明 | 与规划差异 |
|---|---|---|
| `backend/app/agent/tools/base.py` | Tool 基础类、Metadata、Risk/Recovery/Idempotency 枚举、RateLimit、ToolResult 和受控错误 | 增加 RateLimit 错误与 CALLER_KEY 幂等策略 |
| `backend/app/agent/tools/registry.py` | 工具注册、查找、Metadata 列表和 JSON Schema 生成 | 无 |
| `backend/app/agent/tools/paper_read.py` | 包装上传目录中的 PDF 读取，支持页、chunk 和文本摘录 | 无 |
| `backend/app/agent/tools/qdrant_search.py` | 包装 dense + BM25 RRF 混合检索 | 无 |
| `backend/app/agent/tools/neo4j_tools.py` | 包装子图和 research context 查询 | 无 |
| `backend/app/agent/tools/list_papers.py` | 包装图谱论文列表 | 无 |
| `backend/app/agent/tools/create_graph_relation.py` | 受白名单约束、必须审批的图关系创建工具 | 无 |
| `backend/app/agent/tools/evidence.py` | EvidenceDraft 和 paper/vector/neo4j 三类 Extractor | 无 |
| `backend/app/agent/gateway.py` | ToolPolicy、ToolGateway、确认流、retry、timeout、rate limit、Checkpoint 和审计事件 | 增加进程内滑动窗口限流器 |
| `backend/app/repositories/agent.py` | 增加 ToolCall 幂等查询、attempt 更新和 Evidence append-or-get | 无 |
| `backend/app/services/graph_store.py` | 增加白名单关系写入方法 | 为 `create_graph_relation` 提供受控落点 |
| `backend/tests/test_tool_registry.py` | 覆盖默认注册、动态 schema、重复注册和未知工具 | 无 |
| `backend/tests/test_tool_gateway.py` | 覆盖校验、Policy、幂等、审批、拒绝、显式 retry、timeout UNKNOWN 和限流 | 规划外补充限流与拒绝测试 |
| `backend/tests/test_evidence_extractor.py` | 覆盖 vector/Neo4j Evidence、ToolCall refs 和 graph path | 无 |
| `docs/plans/phase-11.md` | 标记阶段完成日期 | 无 |
| `AGENTS.md` | 更新阶段 11 状态和总结入口 | 无 |

## 偏离规划的地方

- 规划中的 `rate_limit` 只要求 Metadata；本阶段同时实现了单进程滑动窗口限流器。它不适用于多进程或分布式部署。
- 新增 `ToolRateLimitError`，使 Gateway 能区分限流失败与普通权限或校验失败。
- `EvidenceRepository` 增加 `append_or_get`，保持数据库唯一约束的同时允许复用相同证据引用，避免重复证据导致 ToolCall 失败。
- `GraphStore.create_relationship` 只接受 `BELONGS_TO`、`PROPOSES`、`COMPARES_WITH`、`IMPROVES_ON` 四类白名单关系，不接受任意 Cypher。
- 阶段 11 只提供 Python Gateway；Agent REST API、审批 UI 和 SSE 事件仍由阶段 13 实现。

## 遗留问题

| 级别 | 描述 | 责任角色 |
|---|---|---|
| P2 | 限流器只存在于当前进程，不能约束多进程或多实例部署 | Backend |
| P2 | Tool 包装层尚未在真实 Neo4j、Qdrant 和完整论文样本上执行端到端集成验证 | Backend |
| P2 | `create_graph_relation` 已完成受控写入和审批状态流，但尚未接入用户审批 API 或前端弹窗 | Backend / Frontend |
| P3 | Tool Gateway 尚未实现独立的 reconciliation callback；`UNKNOWN` 工具调用目前只进入 `WAITING_FOR_INPUT` | Backend |
| P3 | 直接调用 `BaseTool.execute()` 在 Python 层仍可行；当前阶段通过 Registry/Gateway 约定保证受控执行，尚未强制运行时代理 | Backend |

## 下一阶段就绪状态

阶段 12 可以在 ToolRegistry、ToolPolicy 和 ToolGateway 上实现 Router、Planner、Orchestrator、Validator 和 Memory。Orchestrator 应负责给 Step 分配 `action_id`，调用 Gateway，消费 ToolCall/Evidence/Event/Checkpoint，并处理 `AWAITING_APPROVAL`、`UNKNOWN`、retry 和 re-plan。

## 验证结果

- 后端全量回归：`109 passed, 2 skipped, 7 warnings`
  - `python -m pytest tests -q -p no:langsmith -p no:cacheprovider --disable-warnings`
- 阶段 11 定向测试：`11 passed`
  - `python -m pytest tests/test_tool_registry.py tests/test_tool_gateway.py tests/test_evidence_extractor.py -q -p no:langsmith -p no:cacheprovider --disable-warnings`
- 覆盖内容：动态 schema、默认工具注册、Policy 交集、审批拦截与恢复、拒绝不执行、幂等 key 复用、显式 retry、attempt 稳定、timeout/UNKNOWN、滑动窗口限流、Evidence 生成与 ToolCall refs、append-only 和重复证据复用。
- 未运行前端测试；本阶段没有前端改动。
