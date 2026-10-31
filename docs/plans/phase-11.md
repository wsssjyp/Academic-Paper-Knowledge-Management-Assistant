# 阶段 11 规划 — Tool Registry、Policy 与 Gateway

**日期**：2026-09-17
**Planner**：Codex（主 agent）
**状态**：已完成（2026-09-18）

## 前置条件

- 阶段 10 完成，Agent 数据模型、Repository、Checkpoint 和 Worker 骨架可用。
- 现有 parser、tag_extractor、vector_store、graph_store、bm25_index 保持可用。

## 本阶段目标

实现统一工具层：Tool Registry、Tool Metadata、Tool Policy、Tool Gateway 和 Tool-specific EvidenceExtractor。本阶段不实现 Router、Planner、Validator 和前端。

## 工具原则

- 代码优先定义工具，LLM 只看到生成的 JSON Schema。
- 工具参数由 Pydantic `args_model.model_json_schema()` 动态生成。
- 所有执行都经过 Tool Gateway。
- 副作用工具统一由 Policy 决定是否需要确认。
- 工具不直接改 Step 状态。

## v1 工具清单

只读工具：

```text
paper_read
qdrant_hybrid_search
neo4j_subgraph_query
neo4j_research_context
list_papers
```

副作用工具：

```text
create_graph_relation
requires_approval = true
```

第一版不开放：

```text
任意 Cypher 写入
删除论文 / 关系 / 索引
文件系统操作
外部网页 / API 调用
代码执行
```

## Tool Metadata

```text
name
description
args_model
read_only
side_effect
risk_level
requires_approval
idempotency_strategy
recovery_strategy        RETRY | RECONCILE | MANUAL
timeout_ms
max_retries
rate_limit
allowed_scopes
evidence_supported
cost_estimate
version
```

`parameters_schema` 不手工维护，由 `args_model.model_json_schema()` 生成。

`rate_limit` 使用结构化对象：

```json
{
  "window_seconds": 60,
  "max_calls": 10,
  "scope": "tool"
}
```

## Tool Policy

```text
有效工具范围 =
  Router.allowed_tools
  ∩ mode_allowed_tools
  ∩ user_permission
  ∩ policy_allowlist
```

只读工具默认自动执行。`side_effect=true` 或 `risk_level=high` 必须确认。

## Tool Gateway

Gateway 职责：

```text
参数校验
权限检查
Confirmation 判断
idempotency 检查
执行 / Retry
超时 / 限流
审计记录
```

执行流程：

```text
PENDING
  -> EXECUTING
  -> 外部调用
  -> SUCCEEDED / FAILED / UNKNOWN
```

确认流程：

```text
requires_approval=true
  -> ToolCall=AWAITING_APPROVAL
  -> ApprovalRequest=PENDING
  -> Event=approval_required
  -> Checkpoint
```

批准后先提交状态，再执行外部 Tool，不把外部调用放进 SQLite 事务。

## 幂等与恢复

`action_id` 表示业务动作身份，跨 Run 稳定。

```text
idempotency_key =
  hash(tool_name + action_id + canonical_args)
```

`run_id` 不参与业务幂等键。

Recovery：

```text
read_only -> RETRY
side_effect + safe_retry -> 复用 action_id/idempotency_key 重试
side_effect + reconcile -> reconcile 后更新
无法确认 -> ToolCall=UNKNOWN、Run=WAITING_FOR_INPUT
```

## EvidenceExtractor

每个 Tool 可提供对应 Extractor：

```text
qdrant_hybrid_search -> chunk + score + excerpt
paper_read -> page/chunk + excerpt
neo4j_* -> graph_path + node/relation 摘要
```

Evidence append-only，ToolCall 只保存 `evidence_refs`。

## 后端任务

| 文件/目录 | 任务 |
|---|---|
| `backend/app/agent/tools/base.py` | Tool 基类、Metadata、ToolResult、ToolError |
| `backend/app/agent/tools/registry.py` | 注册表、schema 生成、工具查找 |
| `backend/app/agent/tools/paper_read.py` | 包装论文读取 |
| `backend/app/agent/tools/qdrant_search.py` | 包装 Qdrant dense + BM25 混合检索 |
| `backend/app/agent/tools/neo4j_tools.py` | 包装子图和推荐上下文查询 |
| `backend/app/agent/tools/list_papers.py` | 包装论文列表 |
| `backend/app/agent/tools/create_graph_relation.py` | 实现需确认的图关系创建 |
| `backend/app/agent/tools/evidence.py` | 定义 Evidence 和 Tool-specific EvidenceExtractor |
| `backend/app/agent/gateway.py` | Tool Gateway、Policy、确认、幂等、恢复 |
| `backend/tests/test_tool_registry.py` | 覆盖注册、schema、metadata |
| `backend/tests/test_tool_gateway.py` | 覆盖校验、确认、幂等、超时、UNKNOWN |
| `backend/tests/test_evidence_extractor.py` | 覆盖证据生成和 append-only |

## 实现顺序

1. 实现 Tool 基类和 Metadata。
2. 实现 Tool Registry 和 Pydantic schema 生成。
3. 包装现有只读服务为 Tool。
4. 实现 `create_graph_relation`。
5. 实现 Gateway、Policy、幂等和恢复。
6. 实现 EvidenceExtractor。
7. 从 Step 1 起同步编写测试。

## 验证标准

- 所有工具只能通过 Gateway 执行。
- 只读工具自动执行，副作用工具必须确认。
- `parameters_schema` 由 args_model 动态生成。
- `action_id` 和 `idempotency_key` 在 retry/resume 中保持稳定。
- `UNKNOWN` 工具调用按 recovery_strategy 正确处理。
- Evidence 只追加，ToolCall 只保存引用。
- 相关 pytest 通过。

## 不涉及内容

- 不实现 Router、Planner、Validator。
- 不接入前端 Agent 工作台。
- 不开放删除、任意 Cypher、文件系统或外部 API 工具。

## 阶段完成条件

1. Tool Registry、Metadata、Policy、Gateway 可用。
2. 现有 Qdrant、Neo4j、论文读取能力已包装为受控工具。
3. 确认、幂等、恢复和 Evidence 生成通过测试。
4. 完成 `docs/phases/phase-11.md` 阶段总结。
