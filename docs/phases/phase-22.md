# 阶段 22 — 统一研究对话平台实施记录

状态：进行中（2026-10-16），未登记完成。

## 本轮实现

- 统一 `/chat` 研究对话与旧页面跳转，保留原项目、会话、队列和审批流程。
- 研究选项固定到 Run；默认库内检索、显式外部开关，并在 MCP 服务端兜底权限。
- 结构化实验卡片、严格证据校验与 Checkpoint 规范化历史；保留跨轮追问和不可变既有回答。
- 只读项目材料 MCP：PDF、文本、DOCX、XLSX 的定位证据、分页、文件完整性与解压检查。
- summary 流式增量、生成批次/偏移和持久事件；修复终态事件超过 100 条时未发完就关闭的问题。
- 自然语言工作区范围准备，复用现有任务授权与候选独立接受；动态范围写 Run 状态供恢复守卫使用。
- 会话改名/归档/恢复、自动标题；新增 `0011_phase22_chat` 迁移，不清理既有会话。
- Compose 共享持久工作区卷；MCP 只读，沙箱仍默认关闭。

## 主要修改范围

后端 schemas、会话仓储/API、Run API/runtime、消息历史序列化、内部控制工具、MCP 契约与材料解析、
迁移和解析依赖；前端 chat 页面与组件、API/类型、导航、旧路由与浏览器测试。

## 验证记录

- 后端组合定向回归：314 passed；最终模型 SDK/Runtime/SSE 定向回归 28 passed（与组合有重叠）。
- PostgreSQL 16.15：阶段 22 与既有状态事务回归 10 passed，覆盖全新库及已有 0010 升级、归档、选项持久化、材料 HTTP MCP 与动态授权范围守卫。
- 真实模型 + 所选材料 MCP + PostgreSQL Checkpoint 重开还原实验卡片：单独 1 passed。
- 配置中的真实模型纯流式结构回答：1 passed。
- 真实 MCP、Qdrant/Embedding、模型 Run/Checkpoint、Redis 和 SSE 原有 5 场景：5 passed。
- 前端 TypeScript 与生产构建通过；阶段 20/22 浏览器回归 14 passed；桌面/移动截图已检查。
- Python compileall、Git diff whitespace、Compose 配置检查通过。
- 进行了两轮有界只读审查；未遗留已确认 P0/P1。审查后真实回归发现的问题按下节修复并定向验证。

复现命令和验收边界见 `docs/testing/phase-22-2026-10-16.md`。上述结果不是全容器部署或沙箱执行验收。

## 真实验收发现的修正

- 初始迁移使用当前 ORM metadata，空库提前已有 archived_at；0011 迁移改为检查列后新增，同时验收已有 0010 数据库。
- 动态授权中断保存使用锁定后的 Run 状态，避免丢失 workspace_task_scope；恢复/重试守卫识别该派生范围。
- 待校验模型 JSON 不对历史 DTO 可见；成功后同一消息 ID 保存完整规范化回答。
- 跟进问题可复用历史已验证证据快照，在上下文预算内保持旧方案；外部开关仍禁止新的网络检索。
- 真实模型曾返回非 JSON，且 SDK 顶层 response_format 与非 strict 工具自动解析冲突。最终使用线上的 JSON object 模式、显式回答 schema 及自有校验；补充真实 SDK HTTP transport 回归和真实模型重开卡片验收。未将失败轮次登记为通过。

## 尚未完成的验收

- OpenSandbox Server 当前未部署/连接，SANDBOX_ENABLED 保持 false；完整离线分析、写作、编译及正文候选接受链路尚未真实验收。
- 本轮使用容器数据库/Redis/Qdrant 与宿主 Python HTTP MCP，未做后端/MCP/web/Nginx 全容器同步发布及共享卷只读权限的完整部署验收。
- 应用环境未执行迁移或版本切换；只操作独立验收数据库与 UUID 测试 schema。
- 阶段保持进行中；阶段 18–21 状态及既有未完成项保持不变。

## 兼容与部署

- MCP contract 2 要求后端与工具服务同步部署；发布前暂停新 Run，并排空现有任务。
- 数据库执行增量迁移；不得用自动清库处理既有历史。
- 旧 `POST /api/v2/recommendations` 返回 410；统一调用 thread/Run API。
- 保持 `agent-state-v1` 与原 Checkpoint；旧版本限制继续遵守独立维护规范。
- 阶段 18–21 的状态、已有验收和未完成事项不受本轮更新影响。
