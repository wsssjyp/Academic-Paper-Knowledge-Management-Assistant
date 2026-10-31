# 阶段 16 总结 — v2 质量与检索优化

**完成日期**：2026-10-08

## 完成内容

阶段 16 的 A/B/C 三部分已完成并通过阶段验收：

- Chunk 级证据：`chunks` 表、chunk dense + BM25 检索、原文读取和引用校验。
- 记忆与恢复：滚动摘要、画像来源、Run checkpoint、孤儿 Run 对账、事件树和 SSE 补拉。
- 工程打磨：分角色模型配置、外部论文检索、readiness 分项状态和前端工作台完善。

## 修改范围

- 后端：`backend/app/models/orm.py`、`agent/`、`repositories/`、`services/`、`routers/`
- 迁移：`backend/alembic/versions/0002_chunks.py`、`0003_event_tree.py`
- 前端：`web/app/`、`web/lib/`
- 规划：`docs/plans/phase-16.md`

## 验证结果

- Phase 16-A/B/C 的定向测试在阶段实施过程中通过。
- 用户于 2026-10-08 确认阶段 16 完成，并要求将状态同步到 `AGENTS.md`。
- 本次同步未重新执行真实 Docker Compose 和 Playwright 基础设施验收。

## 遗留事项

- 后续变更仍需在可用基础设施上执行完整 Compose 与 Playwright 验收。
