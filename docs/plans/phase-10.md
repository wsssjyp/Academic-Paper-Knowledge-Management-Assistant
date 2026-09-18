# 阶段 10 规划 — 自主 Agent 状态与持久化底座

**日期**：2026-09-17
**Planner**：Codex（主 agent）
**状态**：已完成（2026-09-18）

## 前置条件

- 阶段 1 至阶段 9 已完成。
- 旧推荐工作台继续可用，本阶段不修改其对外行为。
- 当前后端仍为 FastAPI + SQLite，单用户本地应用。
- Neo4j、Qdrant、BM25 和论文上传能力保持可用。

## 本阶段目标

建立自主 Agent v1 的数据模型、Repository、持久化状态和进程内异步 Worker 骨架。本阶段不实现 Router、Planner、Tool Gateway、Validator 和前端 Agent 工作台。

## 核心原则

- 新 Agent 系统与旧推荐系统数据完全隔离。
- `events`、`tool_calls`、`evidence`、`messages` 采用 append-only 或版本化快照。
- 业务层只依赖 Repository 抽象，不直接写 SQLite。
- 不依赖 FastAPI `BackgroundTasks` 作为可靠 Job 系统。

## 状态模型

```text
Job:
  QUEUED
  RUNNING
  SUCCEEDED
  FAILED
  CANCELLED

Run:
  RUNNING
  WAITING_APPROVAL
  WAITING_FOR_INPUT
  PAUSED
  SUCCEEDED
  FAILED
  CANCELLED
```

`Job.status` 由最新 `Run` 派生，不作为独立状态源。

## SQLite 表

### conversations

```text
id
legacy_thread_id          nullable
created_at
updated_at
```

### turns

```text
id
conversation_id
parent_turn_id            nullable
resumes_run_id            nullable
type                      user | clarification
content
created_at
```

### jobs

```text
id
conversation_id
root_turn_id
status
created_at
updated_at
```

### runs

```text
id
job_id
root_turn_id
plan_id                   nullable
plan_version              nullable
mode
status
failure_code              nullable
control_code              nullable
actor_id
started_at                nullable
finished_at               nullable
created_at
updated_at
```

### plans

```text
id
turn_id
version
mode
status
summary
expected_outcome
estimated_steps
created_at
finished_at              nullable
```

### steps

```text
id
plan_id
action_id
tool_name
args_json
status
dependencies_json
max_retries
expected_output_schema_json
evidence_refs_json
supersedes_step_id        nullable
started_at                nullable
finished_at               nullable
created_at
```

### tool_calls

```text
id
run_id
step_id
action_id
tool_name
args_json
arguments_snapshot_json
status
attempt
idempotency_key
result_json               nullable
error_json                nullable
evidence_refs_json
approval_id               nullable
actor_id
started_at                nullable
finished_at               nullable
created_at
```

`ToolCall.status`：

```text
PENDING
EXECUTING
AWAITING_APPROVAL
SUCCEEDED
FAILED
UNKNOWN
CANCELLED
```

### approvals

```text
id
run_id
tool_call_id
status                    pending | approved | rejected | expired
requested_at
decided_at                nullable
actor_id
decision_reason           nullable
```

### checkpoints

```text
id
run_id
version
status
mode
payload_json
created_at
```

Checkpoint 保存“完整的可恢复执行状态”，包括当前 Plan/Step、pending tool calls、approval context、usage、idempotency 和必要的引用。消息、事件和证据不重复塞入 Checkpoint。

### agent_events

```text
id
run_id
seq
event_type
payload_json
created_at
```

事件 append-only，`run_id + seq` 单调递增。

### evidence

```text
id
run_id
step_id
tool_call_id
source_type               vector | neo4j | paper
paper_id                  nullable
chunk_id                  nullable
page                      nullable
excerpt
score                     nullable
graph_path                nullable
content_hash
seq
created_at
```

Evidence append-only。唯一约束：

```text
UNIQUE(source_type, paper_id, chunk_id, page, content_hash)
```

### memory_versions

```text
id
scope_type                global | thread | run
scope_id
version
snapshot_json
source_refs_json
created_at
```

## Repository 抽象

新增 Repository 接口或基类：

```text
ConversationRepository
TurnRepository
JobRepository
RunRepository
PlanRepository
StepRepository
ToolCallRepository
ApprovalRepository
CheckpointRepository
EventRepository
EvidenceRepository
MemoryVersionRepository
```

第一版提供 SQLite 实现，后续可替换 PostgreSQL。

## 进程内 Worker 骨架

实现最小 RunWorker：

```text
POST 创建 Run
  -> 状态 QUEUED
  -> asyncio task 领取
  -> 状态 RUNNING
  -> 当前阶段先允许手动或占位状态推进
```

Worker 必须具备：

```text
异常隔离
状态持久化
停止后不影响 Web 请求
```

本阶段只验证生命周期和持久化，不接入真实 Tool 或 LLM。

## 后端任务

| 文件/目录 | 任务 |
|---|---|
| `backend/app/models/agent.py` | 新增 Conversation、Turn、Job、Run、Plan、Step、ToolCall、Approval、Checkpoint、AgentEvent、Evidence、MemoryVersion 模型 |
| `backend/app/repositories/agent.py` | 新增 Repository 接口和 SQLite 实现 |
| `backend/app/services/agent_store.py` | 初始化新 SQLite schema、约束和索引 |
| `backend/app/services/agent_worker.py` | 实现进程内 Worker 骨架 |
| `backend/app/config.py` | 增加 agent SQLite 路径和 worker 配置 |
| `backend/tests/test_agent_repository.py` | 覆盖 Repository CRUD、事务、约束 |
| `backend/tests/test_agent_checkpoint.py` | 覆盖 Checkpoint 写入、恢复、版本 |
| `backend/tests/test_agent_events.py` | 覆盖 append-only 和 seq 单调性 |

## 实现顺序

1. 设计并落 Pydantic 模型。
2. 创建 SQLite schema 和 Repository。
3. 实现 Job/Run 基础状态流转。
4. 实现 Checkpoint 和 Event 持久化。
5. 接入进程内 Worker 骨架。
6. 从 Step 1 起同步编写 Repository、事务和状态机测试。

## 验证标准

- 新 Agent 表和旧推荐表互相隔离。
- Run、Plan、Step、ToolCall、Approval、Checkpoint、Event、Evidence 可持久化并恢复。
- Checkpoint 保存的是可恢复执行状态，不保存完整消息/事件历史副本。
- 同一 SQLite 事务内可原子写入状态变化和事件。
- Worker 异常不影响 FastAPI 请求。
- 相关 pytest 通过。

## 不涉及内容

- 不实现 Router、Planner、Validator、Tool Gateway。
- 不修改旧 `/api/recommendation-*` 行为。
- 不实现前端 Agent 工作台。
- 不迁移 PostgreSQL 或引入独立 Worker 进程。

## 阶段完成条件

1. Agent 数据模型和 Repository 可用。
2. Job/Run 基础状态机和进程内 Worker 骨架可运行。
3. Checkpoint、Event、Evidence 持久化满足 append-only 和事务要求。
4. 相关测试通过。
5. 完成 `docs/phases/phase-10.md` 阶段总结。
