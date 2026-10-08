# 阶段 17 规划 — Agent 运行边界与工程可靠性优化

**日期**：2026-10-08
**状态**：规划中

## 1. 目标

在阶段 16 完成 chunk 证据、记忆恢复、SSE 和集成测试的基础上，借鉴成熟 Agent
架构，补强长任务、人工交互、大结果产物、多用户隔离和持久化边界。

主要目标：

- 让长研究任务可以异步提交、查询、取消，并把结果幂等写回父会话。
- 让结构化报告、图表和大文本从 checkpoint 和消息正文中分离为 artifact。
- 让信息补充和写操作审批成为显式、可恢复的人工交互流程。
- 让工具暴露范围根据 run mode、用户意图和 Agent 角色动态收敛。
- 为多用户部署补齐认证、会话和数据所有权校验。
- 明确 Postgres 业务表和 LangGraph checkpoint/store 的职责边界，减少重复写入。

## 2. 当前基线

- 主 Agent 位于 `backend/app/v2/agent/runtime.py`，已有 LangGraph checkpoint、
  store、审批、证据校验和 Run 生命周期。
- 工具注册位于 `backend/app/v2/agent/capabilities.py`，已有 `ToolRegistry` 和
  `allowed_tools` 过滤能力，但目前仍偏向静态绑定。
- 子 Agent 位于 `backend/app/v2/agent/subagents.py`，目前是同步一次性子图，
  使用 `InMemorySaver`，父 Agent 会等待子 Agent 完成。
- Run 管理位于 `backend/app/v2/agent/run_manager.py`，完成结果直接写入
  `messages` 表，同时 LangGraph 也保存消息状态。
- 代码执行边界位于 `backend/app/v2/execution.py`，当前只保留接口并显式禁用。
- 线程接口位于 `backend/app/v2/routers/threads.py`，当前未做服务端认证和严格
  user ownership 校验。
- 前端 Agent 页面位于 `web/app/agent/page.tsx`，主要使用轮询获取 Run 和 Event。

## 3. 阶段划分

### Phase 17-A：异步长任务与 artifact 输出

**目标**

让耗时较长的检索、分析和报告生成任务与同步对话解耦，并避免大结果进入
checkpoint 或消息正文。

**API 契约**

- 扩展 `POST /api/v2/threads/{thread_id}/runs`：
  - 请求新增 `kind` 字段：`sync` 或 `async`。
  - `async` 请求仍返回 `202` 和 Run，但 Run 表示已接受排队，不阻塞等待完成。
- 扩展 `GET /api/v2/runs/{run_id}`：
  - 返回 `done`：远端执行是否结束。
  - 返回 `delivered`：终态结果是否已写回父 thread。
  - 返回 `artifact_id`：存在大结果时只返回资源标识。
- 新增 `GET /api/v2/artifacts/{artifact_id}`：
  - 校验归属和有效期。
  - 返回下载或内联内容。
  - HTML 类型设置 `Content-Security-Policy: sandbox allow-scripts`。
  - 支持 `?download=1`。

**持久化操作**

- 为 `runs` 表增加：

```text
kind
done_at
delivered_at
delivery_status
artifact_id
parent_run_id
```

- 新增 `artifacts` 表：

```text
id
thread_id
run_id
user_id
kind
path
mime_type
size_bytes
expires_at
created_at
```

- 新增 Alembic migration，保留旧 Run 记录并默认 `kind=sync`。
- 为异步 Run 增加 Redis Stream 消费逻辑；执行完成时写入 Run output，再通过固定
  message id 将结果幂等投递到父 thread。

**后端任务清单**

- 在 `backend/app/v2/models.py` 和 `backend/app/v2/repositories/conversation.py`
  增加 Run 新字段与 artifact repository。
- 在 `backend/app/v2/services/workers.py` 区分同步和异步执行路径。
- 在 `backend/app/v2/agent/run_manager.py` 增加：
  - `mark_done` 和 `mark_delivered`。
  - 固定 ID 的结果幂等写回。
  - 父会话忙碌、中断或删除时不覆盖状态。
- 新增 `backend/app/v2/routers/artifacts.py`，提供归属校验、TTL 清理和下载。
- 在 `backend/app/v2/agent/runtime.py` 将生成报告和大段输出的工具结果转换为
  artifact 记录，不在 ToolMessage 中返回完整正文。

**前端任务清单**

- 在 `web/lib/api.ts` 增加异步 Run 查询和 artifact 下载方法。
- 在 `web/app/agent/page.tsx` 增加异步 Run 状态、投递状态和 artifact 入口。
- 将固定 interval 轮询改为带退避和取消的轮询器，避免切换线程后继续更新旧状态。

**测试**

- 异步 Run 创建后立即返回，不阻塞 HTTP 请求。
- 异步 Run 完成后 `done=true`，但父会话忙碌时 `delivered=false`。
- 父会话恢复可写后结果只写入一次。
- artifact 不存在、过期或不属于当前用户时返回正确错误。
- 重复轮询不会重复写入消息或 artifact。

**验收标准**

- 长任务可以通过 `done/delivered` 区分执行完成和结果投递。
- 大结果只保存在 artifact，checkpoint 和消息正文只保留轻量记录。
- artifact 支持下载、TTL 和归属校验。

### Phase 17-B：人工交互与工具动态披露

**目标**

把人工交互拆成信息补充和操作审批，并让工具集合根据当前运行上下文动态收敛。

**API 契约**

- 保留 `POST /api/v2/runs/{run_id}/resume`，扩展 resume payload 支持：

```json
{
  "type": "approval",
  "decisions": [
    {"tool_call_id": "...", "action": "approve"},
    {"tool_call_id": "...", "action": "reject"}
  ]
}
```

以及：

```json
{
  "type": "information_request",
  "information": "..."
}
```

- Run state 中新增：

```text
pending_tool_calls
interrupt_type
clarification
approval_actions
```

**后端任务清单**

- 在 `backend/app/v2/agent/state.py` 中增加多工具待审批和澄清状态。
- 在 `backend/app/v2/agent/runtime.py` 中：
  - 收集同一轮模型返回的所有需要审批的工具，而不是只保留第一个。
  - 审批拒绝时生成 rejected receipt，不执行真实写操作。
  - 增加 `request_additional_info` 本地工具，调用 `interrupt()` 暂停并等待补充。
- 在 `backend/app/v2/agent/middleware.py` 中保留 `ClarificationMiddleware`，
  但将短文本判断改为可配置的补充信息触发，不替代模型主动调用。
- 在 `backend/app/v2/agent/capabilities.py` 中增加工具可见性策略：

```text
visibility: always | mode | intent | role
dynamic_schema_hook
```

- 新增 `ToolRegistry.resolve_for_run(mode, intent, allowed_tools)`。
- 将低频工具、写操作工具和外部工具按 run mode 和用户意图决定是否绑定。
- 对参数结构复杂的外部工具采用两阶段调用：先获取真实 schema，再生成参数。

**前端任务清单**

- 在 `web/app/agent/page.tsx` 将审批面板改为支持多个 action。
- 增加信息补充输入面板，并与审批面板状态隔离。
- 中断恢复时只提交当前 `interrupt_id` 对应的 resume payload。

**测试**

- 同一轮存在多个审批工具时，所有 action 都被收集并处理。
- 拒绝动作不执行写操作，且能生成可追踪 receipt。
- 信息不足时暂停，resume 后继续原 checkpoint。
- 不同 mode 下工具绑定集合不同。
- 普通请求不暴露低频管理工具。

**验收标准**

- 人工审批支持多个 action 的 approve/reject。
- 信息补充与审批是两种独立、可恢复的中断。
- 工具暴露范围随 run mode 和意图收敛，模型上下文不会持续膨胀。

### Phase 17-C：多用户隔离与持久化边界

**目标**

为多人部署增加认证、会话和归属校验，并明确业务表与 LangGraph 持久化的职责。

**API 契约**

- 新增认证接口：

```text
POST /api/v2/auth/register
POST /api/v2/auth/login
GET  /api/v2/auth/me
POST /api/v2/auth/logout
```

- 使用 HttpOnly Cookie 保存会话，默认有效期 7 天。
- 所有 thread、run、artifact、profile 接口从服务端认证上下文解析 `user_id`，
  不再信任客户端任意传入。
- thread 不存在或不属于当前用户时统一返回 404。

**持久化操作**

- 新增 `users` 表：

```text
id
username
password_hash
created_at
updated_at
```

- 新增 `auth_sessions` 表：

```text
id
user_id
token_hash
expires_at
created_at
revoked_at
```

- 密码使用随机盐 PBKDF2 或 Argon2 保存，数据库只保存会话 token 摘要。
- `threads`、`runs`、`artifacts`、`profile` 和事件查询增加 user ownership 条件。

**持久化边界调整**

- LangGraph Checkpointer 作为 Agent 执行和中断恢复的 canonical 状态。
- Postgres thread/run/event 表作为 UI 元数据、审计和事件补拉来源。
- `RunManager._complete()` 不再把同一份 assistant message 同时写入两套系统，
  改为明确一个展示消息来源，另一个仅作为执行状态或投影。
- 历史消息接口优先从 LangGraph state 重建展示记录，Postgres 仅保存 thread/run
  索引和最终消息快照，避免两边内容漂移。

**后端任务清单**

- 新增 `backend/app/v2/auth.py` 和 `backend/app/v2/repositories/auth.py`。
- 新增 `backend/app/v2/routers/auth.py`。
- 增加 FastAPI 认证依赖，保护 v2 业务接口。
- 在 `backend/app/v2/routers/threads.py`、`runs.py`、`profile.py` 和新增
  `artifacts.py` 中加入归属校验。
- 调整 `backend/app/v2/agent/run_manager.py` 和
  `backend/app/v2/repositories/conversation.py`，避免消息双写漂移。
- 保留单用户开发模式，但要求通过环境变量显式启用匿名默认用户。

**前端任务清单**

- 增加登录和注册页面，或最小化登录面板。
- `web/lib/api.ts` 使用 `credentials: "include"` 发送 Cookie。
- 删除 `default_user` 硬编码，从 `/auth/me` 恢复当前用户。
- thread、run、profile 页面处理 401 和 404，清理本地缓存。

**测试**

- 注册、登录、退出和会话过期。
- 用户只能访问自己的 thread、run、artifact 和 profile。
- 不存在和无权访问返回相同 404，无法探测其他用户资源。
- 服务重启后会话仍可恢复。
- 多用户并发运行不会串写消息或事件。

**验收标准**

- API 用户身份来自认证会话，而不是客户端参数。
- 所有用户资源都有所有权校验。
- 未登录访问受保护接口返回 401。
- Postgres 和 LangGraph 之间消息状态有明确 canonical 边界。

## 4. 跨阶段约束

- 每个子阶段使用 `phase/17-{a|b|c}-{short-description}` 分支。
- Commit message 使用英文，格式为 `feat/fix/refactor/test/docs: description`。
- 普通实现阶段不修改 `AGENTS.md`，只在子阶段完成或架构变化时更新。
- Review 最多 2 轮，仍有 P0/P1 时停止并报告。
- 每个子阶段完成前运行定向测试。
- 合并前完成相关测试，不允许绕过 Review 直接合并。
- 保留当前 LangGraph 主图、Tool Registry、Governance、Approval 和 Event 机制，
  不推倒重写。

## 5. 不涉及内容

- 不实现 K8s 或跨机器分布式任务调度。
- 不重新引入 SQLite、Neo4j 或 ChromaDB。
- 不在本阶段实现完整 RBAC、组织、团队和权限组。
- 不在本阶段实现 OpenSandbox 或真实远端代码执行，仅保留执行边界。
- 不实现技能市场或通用 skill 安装协议。
- 不在本阶段把前端升级为新的全局状态库。

## 6. 假设

- Phase 16 的 chunk 证据、SSE、事件补拉、记忆和 Run 恢复机制保持稳定。
- 当前 Postgres、Redis、Qdrant 和 LangGraph 依赖继续作为 v2 基础设施。
- 多用户认证优先使用 Postgres，不额外引入 MySQL。
- 异步任务复用现有 Redis Stream 和 worker，不引入独立 Agent Protocol 服务。
- artifact 文件保存在本地共享目录，单实例部署可满足当前阶段需求。

## 7. 建议顺序

```text
Phase 17-A：异步长任务与 artifact 输出
  ↓
Phase 17-B：人工交互与工具动态披露
  ↓
Phase 17-C：多用户隔离与持久化边界
```

