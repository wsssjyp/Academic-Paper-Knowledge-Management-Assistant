# 阶段 17 总结 — Agent 运行边界与工程可靠性优化

**完成日期**：2026-10-08

## 完成内容

### Phase 17-A：异步长任务与 artifact 输出

- Run 新增 `kind`、`done_at`、`delivered_at`、`delivery_status`、
  `artifact_id`、`parent_run_id`。
- 新增 `artifacts` 表、artifact repository 和下载接口。
- 大结果写入 artifact 文件，Run output 和消息正文只保留摘要与 artifact 引用。
- Run 完成与结果投递拆分，使用固定 message id 幂等写回父 thread。
- Worker 增加交付轮询和过期 artifact 清理。
- 前端 Agent 页面支持 sync/async、done/delivered 状态和 artifact 下载。

### Phase 17-B：人工交互与工具动态披露

- 同一轮多个写工具审批全部收集，并支持逐个 approve/reject。
- 新增 `request_additional_info` 工具，信息补充和审批成为独立中断。
- Run state 支持 `pending_tool_calls`、`approval_actions`、`interrupt_type`。
- ToolRegistry 增加 `resolve_for_run`，按 run mode、intent 和 role 收敛工具集合。
- 短文本自动澄清改为显式配置，不再默认替代模型主动补充信息。
- 前端支持多审批 action 和独立信息补充面板。

### Phase 17-C：多用户隔离与持久化边界

- 新增用户密码哈希、服务端 session、HttpOnly Cookie 认证和认证路由。
- 受保护接口从认证上下文解析 `user_id`，不再信任客户端传入身份。
- Thread、Run、Event、Artifact、Profile 增加归属检查和统一 404 行为。
- 前端新增登录/注册页面，API 请求统一携带 Cookie。
- Postgres message 明确为 UI projection，LangGraph checkpoint 继续作为执行和恢复的
  canonical state。

## 主要文件

- 后端：`backend/app/auth.py`、`backend/app/api/auth.py`、
  `backend/app/api/artifacts.py`
- 运行时：`backend/app/agent/runtime/core.py`、
  `backend/app/agent/runtime/run_manager.py`、
  `backend/app/agent/tools/capabilities.py`
- 持久化：`backend/app/models/orm.py`、`repositories/`、`services/workers.py`
- 迁移：`backend/alembic/versions/0004_phase17_runtime.py`
- 前端：`web/app/agent/page.tsx`、`web/app/login/page.tsx`、`web/lib/api.ts`
- 测试：`backend/tests/test_phase17_runtime.py`

## 验证结果

- `python -m pytest -q`：50 passed。
- `npm run build`：编译、TypeScript 检查和 11 个静态页面生成通过。
- `python -m alembic upgrade head --sql`：迁移 SQL 生成成功。

## 与原计划的偏差

- 为降低一次迁移的复杂度，Phase 17-A/B/C 的持久化变更合并到
  `0004_phase17_runtime.py`。
- artifact 当前保存在本地共享目录，符合阶段 17 的单实例部署假设。
- Postgres message 保留为展示 projection，而不是删除该表或完全重做历史消息接口。

## 遗留事项

- 真实 Docker Compose、Postgres、Redis、Qdrant 和 Playwright 端到端验收仍需在完整
  基础设施环境中执行。
- artifact 分布式存储、完整 RBAC、团队权限和跨机器任务调度不在本阶段范围。
