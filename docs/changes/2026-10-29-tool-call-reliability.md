# 工具调用可靠性完善实施记录

日期：2026-10-29。依据 `docs/plans/tool-call-reliability.md` 实施。

## 已实施

1. 新增 `app/reliability/{errors,retry,guards}.py`：版本化安全错误、HTTP/SDK 故障分类、full jitter、Retry-After、共享总时限、Redis 原子 Token Bucket 和熔断。
2. Governance 和 Runtime 在创建审批、执行日志前预检参数；字段错误与错误 JSON 可反馈模型，两次修正上限进入 Checkpoint 预算。混合工具组只审批合法写调用；无法配对的调用标识明确终止。
3. Receipt 保留原字段，新增可选 `error_detail`。权限、内部故障、契约故障和未知写结果按程序策略停止；工具事件持久化失败不再静默忽略。
4. 普通只读 MCP 调用至多两次；外部多来源检索由服务端逐来源重试，MCP Client 不重放整组。Embedding SDK 关闭内部重试；调用等待、结果查询及模型调用纳入可用时间预算。
5. 每个逻辑工具有独立的尝试计数和回调，嵌套子 Agent 继承父任务时限但不共享工具尝试计数。远程尝试在 Store 中先记录再请求，恢复时保留计数与已知消耗。
6. 服务端与客户端未知写结果统一停止。普通 Run 重试查询数据库状态，不再匹配英文错误文本；相同业务操作在换 call ID、说明或 Run 后仍被未核对写记录阻止。现有关系写入、成功记录与持久占用事务边界保持。
7. 增加归属校验的只读操作列表/详情和 Run 工具指标接口。聊天页展示参数修正、重试及待核对状态；未知结果隐藏普通重试，提供只读查询；SSE 订阅工具重试事件。
8. 分布式保护默认关闭；启用必须提供全部依赖的有限正配额，否则配置校验拒绝启动。没有内存额度 fallback。初始采用立即拒绝，等待队列长度为零；业务执行前拒绝并返回等待建议。
9. 熔断按依赖隔离，只统计连接、超时和相关服务错误。分布式半开探测有独占标识和期限；业务与权限错误不计故障。半开结果写入失败记录日志，不将已提交写入改报为失败。
10. Worker 消费者标识改为实例唯一。Redis Streams 初始化、读取及确认失败可重连，退避有上限且可由 stop_event 终止；Run SQL 队列继续负责通知丢失后的补发。
11. MCP contract 升为 **4**。增加重试归属和外部来源状态字段；客户端规范 MCP 路径尾斜杠并禁止自动跟随重定向，避免代理重定向更换主机后丢失鉴权。

## 文件范围

- 治理与 Runtime：`backend/app/agent/{governance.py,mcp/client.py,runtime/,state/definitions.py,tools/capabilities.py}`。
- 服务端与持久化：`backend/app/{mcp_tools/,repositories/tool_operations.py,api/runs.py,reliability/,config.py}`。
- 网络服务及队列：`backend/app/services/{paper_search.py,vector_store.py,workers.py,redis_streams.py}`。
- 前端：`web/components/{ResearchChat.tsx,ResearchTimeline.tsx}`、`web/lib/{api.ts,types.ts}`。
- 测试：新增 `test_tool_reliability.py`、`test_reliability_integration.py` 和硬退出夹具；适配旧断言及 SQL 替身；扩展聊天 E2E。
- 部署验收：`deploy/compose.reliability.yml`、`deploy/reliability/`。

## 验收配置与运行方式

分布式保护的配置示例位于独立验收 Compose。速率仅为隔离环境测试值，不作为供应商生产配额。

```powershell
docker compose -f deploy/compose.reliability.yml config --quiet
docker compose -f deploy/compose.reliability.yml up -d
docker compose -f deploy/compose.reliability.yml run --rm --no-deps acceptance
python deploy/reliability/faults.py
python deploy/reliability/queue_sse.py
```

编排使用 `paper-reliability-acceptance` 独立项目、专用卷和数据库；不加载 `backend/.env`。模型凭证明确留空，沙箱关闭。应用依赖由 `RELIABILITY_BASE_IMAGE` 提供（本轮使用本机 `paper-assistant-backend:latest`），源码以只读挂载验证；这是验收编排，不是可发布的不可变镜像。Bootstrap 验证 MCP 1.27.0 和源码加载位置；脚本用 `PYTHONPATH=/app` 防止误加载基镜像内旧包。

`faults.py` 在杀进程和恢复数据库前校验容器所属项目/服务；只操作该项目实例及随机命名恢复库。`queue_sse.py` 创建独立测试用户、项目和会话，验证故障路径，不调用真实模型。

## 部署边界与待验收项

- 无新增业务数据库字段或 Alembic revision。本轮只在独立验收库应用现有迁移，未迁移原应用。
- API/Worker/MCP 必须协调升级到 contract 4；混用旧契约会被发现阶段拒绝。
- 普通部署的 `SERVICE_PROTECTION_ENABLED` 继续默认为 false；启用前设置全部配额，并针对实际供应商和负载校准阈值。
- Redis 重连保护不等同于完整 ingestion pending-entry 回收；本次真实通知丢失验收以具有 SQL 权威队列的 Agent Run 为范围。
- 真实供应商限流/断服、模型工具选择质量、沙箱及成功研究任务在进程切换时的完整恢复仍待独立验收。
- 保留 `agent-state-v1`、原历史和数据；不改变阶段 18–26 的状态和结论，不修改 AGENTS.md。
