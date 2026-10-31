# 工具调用可靠性验证记录

日期：2026-10-29。环境：Windows / Python 3.11，独立 Docker PostgreSQL 16、Redis 7、Qdrant、HAProxy 3.0。

## 已获得证据

| 范围 | 结果 | 证据边界 |
|---|---|---|
| 后端治理、MCP、Runtime、状态机、编译、SSE、队列定向回归 | 一轮 344 项通过 | 包含真实 HTTP MCP 协议及真实 PG/Redis 测试；没有将整个项目全量测试登记为通过 |
| 嵌套子 Agent、独立尝试预算与参数反馈 | 一轮 96 项定向回归通过 | 包含专业角色和持久子任务离线回归；模型为脚本替身 |
| 收尾定向回归 | 80 项工具/队列/子任务、20 项上下文 Runtime/API 通过 | 增加 Redis 重连、SDK 错误分类和配额校验；上下文测试使用其隔离夹具 |
| 后续扩展的真实服务回归 | 7 项通过 | 包含新 Run 换 call ID/说明的拦截、归属校验、真实进程硬退出和 Redis 半开竞争 |
| 前端 TypeScript | `npx tsc --noEmit` 通过 | 类型检查 |
| 聊天页 Playwright | 7 项通过 | API fixture；真实浏览器，覆盖核对入口、无重放 POST、刷新恢复及重试/参数错误标签 |
| 响应式截图 | 1440 / 768 / 390 三种宽度通过 | `.taste-skill/tool-reliability/reconcile-*.png`，已目视检查且无横向溢出 |
| 双 API / 双 MCP + HAProxy | 就绪及 contract 4 发现通过 | 真实 HTTP 与独立基础设施，不调用真实模型 |
| 杀掉一个 API 和一个 MCP 后访问 | 剩余实例通过；重启后恢复通过 | 真实进程终止和就绪摘除，不宣称整个系统无单点 |
| 独立库逻辑备份恢复 | 通过 | pg_dump → 随机恢复库 → marker 校验，恢复库随后删除 |
| Redis 通知丢失与消费者重连 | 通过 | 断开期间创建的两个 Run 持久入 SQL；Redis 恢复后自动处理 |
| Run 入队幂等与会话串行 | 通过 | 同 key 返回相同 Run；队列顺序及终态恢复通过；使用未配置模型的失败路径 |
| SSE Last-Event-ID 回放 | 通过 | 真实隔离 API，回放与持久事件序号一致且不重复，包含终态事件 |

离线定向测试通过子进程环境明确设置 `CONTEXT_MANAGEMENT_ENABLED=false`，防止本机 `.env` 的已启用上下文功能连接普通数据库；未修改用户配置。真实 PG 测试只读取显式 `TEST_MCP_POSTGRES_URL`，使用随机 `mcp_test_*` schema 并清理自有 schema；Redis 测试只清理自有随机前缀。

## 写入进程故障验证

`tests/fixtures/reliability_write_crash.py` 在独立子进程调用真实业务和 PostgreSQL，以 `os._exit` 强制退出，不执行 Python 异常清理。

| 故障点 | 数据库结果 | 恢复结果 |
|---|---|---|
| 占用提交后、业务开始前 | operation=executing；关系数 0 | 拒绝自动重放 |
| 业务写入后、事务提交前 | operation=executing；业务事务回滚，关系数 0 | 拒绝自动重放 |
| 事务成功后、响应返回前 | operation=succeeded；关系数 1 | 复用持久成功结果，关系数仍为 1 |

这些是实进程、实数据库验证；没有把它们称为真实外部副作用系统的 exactly-once 保证。

## 隔离验收中发现并修复

1. MCP `/mcp` 跳转 `/mcp/` 时，代理改写 Host 造成跨主机重定向，鉴权头被 HTTP 客户端移除。客户端规范尾斜杠并禁止跟随重定向。
2. 验收脚本位于 `/acceptance`，Python 曾加载基镜像 site-packages 内旧应用。编排显式设置 `PYTHONPATH=/app` 并增加源码位置检查，随后重跑通过。
3. Redis Streams 消费任务缺少初始化/读取/确认故障的重连边界。已补可取消的抖动退避，并通过真实 Redis 停止/恢复的 SQL 排队与 SSE 验收。
4. 嵌套调用的 ContextVar 曾可能共享尝试计数。每个逻辑工具改用独立计数、回调及父级时限上界，并加入回归。

## 未登记为通过

- 真实聊天/Embedding 供应商的限流、故障和工具调用质量。
- 启用上下文管理的普通应用数据全链路，以及真实沙箱/编译恢复。
- 成功研究任务运行中 API/Worker 故障的完整恢复；本轮队列/SSE 验收使用模型未配置的失败路径。
- 普通部署切换、原应用迁移、生产负载压测和 PostgreSQL/Redis/Qdrant 主备容灾。

独立验收使用的模型凭证为空，未将故障路径输出当作真实模型验收。阶段 18–26 的状态与结论保持原样。
