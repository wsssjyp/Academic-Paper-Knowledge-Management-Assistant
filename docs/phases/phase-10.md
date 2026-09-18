# 阶段 10 完成总结 — 自主 Agent 状态与持久化底座

**完成日期**：2026-09-18

**Planner**：`docs/plans/phase-10.md`

## 阶段概述

本阶段建立了自主 Agent v1 的独立 SQLite 持久化底座。新增 Conversation、Turn、Job、Run、Plan、Step、ToolCall、Approval、Checkpoint、AgentEvent、Evidence 和 MemoryVersion 十二类模型与 Repository，未复用或修改旧推荐系统的 thread/message/profile 表。

Job 状态只作为最新 Run 状态的派生缓存；Run 状态流转和事件写入可在同一 SQLite 事务内完成。Checkpoint、Event、Evidence 和 MemoryVersion 均保留版本或追加记录，Evidence 通过内容哈希和定位字段去重。进程内 Worker 使用 asyncio 队列领取 Job，具备异常隔离、状态持久化和停止/启动能力，默认处理器仅完成生命周期占位，不调用真实 Tool 或 LLM。

## 实际实现的文件清单

| 文件 | 说明 | 与规划差异 |
|---|---|---|
| `backend/app/models/agent.py` | 新增 Agent 状态枚举、时间戳及十二类 Pydantic 记录模型 | 增加 FailureCode、ControlCode 和阶段后续状态枚举 |
| `backend/app/repositories/__init__.py` | 导出 AgentStore | 无 |
| `backend/app/repositories/agent.py` | 实现 SQLite schema、事务助手、十二类 Repository 和 AgentStore 组合入口 | 使用具体 Repository 类加 BaseAgentRepository，暂不引入 Protocol |
| `backend/app/services/agent_worker.py` | 实现 asyncio Job 队列、Run 领取、占位完成、异常隔离和停止流程 | 增加 Worker 生命周期测试；默认处理器只自动完成占位 Run |
| `backend/app/config.py` | 增加 Agent SQLite 路径和 Worker 并发/轮询配置 | 无 |
| `backend/app/main.py` | 启动时初始化 Agent schema、启动 Worker，关闭时停止 Worker | 不改旧推荐路由和存储 |
| `backend/.env.example` | 增加 Agent DB 与 Worker 环境变量 | 无 |
| `backend/tests/conftest.py` | 增加隔离的 AgentStore fixture | 无 |
| `backend/tests/test_agent_repository.py` | 覆盖 CRUD、关系、状态派生、约束和旧存储隔离 | 无 |
| `backend/tests/test_agent_checkpoint.py` | 覆盖版本递增、恢复载荷和唯一版本约束 | 无 |
| `backend/tests/test_agent_events.py` | 覆盖事件 seq、append-only、原子状态事件和 Evidence 去重 | 无 |
| `backend/tests/test_agent_worker.py` | 覆盖 Job 领取、占位完成、异常隔离、继续处理和启动前拒绝入队 | 规划外补充 |
| `docs/plans/phase-10.md` | 标记阶段完成日期 | 无 |
| `AGENTS.md` | 更新阶段 10 状态和总结入口 | 无 |

## 偏离规划的地方

- Repository 采用 `BaseAgentRepository` 加 SQLite 具体类，而不是额外维护一组运行时 Protocol；第一版只有一个存储实现，避免重复声明相同 CRUD 契约。
- Worker 默认处理器会在测试和本地占位运行时自动将 Run 推进到 `SUCCEEDED`，用于验证生命周期；阶段 12 接入 Orchestrator 后必须替换为真实执行器。
- Agent schema 使用 `schema_version = 1` 标记当前定义，但未实现独立迁移框架；阶段 10 只保证首次建表和幂等初始化。
- 新增 `test_agent_worker.py`，因为规划的验证标准要求 Worker 异常不影响 Web 请求，单靠 Repository 测试无法覆盖该边界。

## 遗留问题

| 级别 | 描述 | 责任角色 |
|---|---|---|
| P2 | 事件 seq 通过 SQLite `BEGIN IMMEDIATE` 串行写入，但尚未执行真实多进程竞争测试 | Backend |
| P2 | Worker 默认占位处理器会直接完成 Run，尚未接入真实 Orchestrator、Tool Gateway 和预算控制 | Backend |
| P3 | Repository 目前只提供 SQLite 实现，PostgreSQL 或其他实现需要后续抽象验证 | Backend |
| P3 | 尚未增加 schema migration 表；未来变更字段时需要补明确迁移版本 | Backend |

## 下一阶段就绪状态

阶段 11 可以在当前 Repository、Checkpoint、Event、Evidence 和 Worker 接口上实现 Tool Registry、Policy 与 Gateway。Tool Gateway 应继续只写 ToolCall/Evidence/Event，不直接修改 Step 状态，并复用本阶段的 SQLite 事务和幂等键能力。

## 验证结果

- 后端全量回归：`98 passed, 2 skipped, 7 warnings`
  - `python -m pytest tests -q -p no:langsmith -p no:cacheprovider --disable-warnings`
- 阶段 10 定向测试：`12 passed`
  - `python -m pytest tests/test_agent_repository.py tests/test_agent_checkpoint.py tests/test_agent_events.py tests/test_agent_worker.py -q -p no:langsmith -p no:cacheprovider --disable-warnings`
- 覆盖内容：Agent 表与旧推荐表隔离、Repository CRUD、Run 状态机、Job 状态派生、外键和唯一约束、Checkpoint 版本、Event seq 与原子写入、Evidence append-only/dedup、Worker 生命周期和异常隔离。
- 未运行前端测试；本阶段没有前端改动。
