# RabbitMQ 任务投递收敛

## 范围与结果

新部署的论文解析、入库、Agent Run、确定性编译和上下文整理默认使用 RabbitMQ。PostgreSQL 的事务 Outbox、任务状态、重试计划、执行锁、会话顺序和 Checkpoint 保持权威；Redis 保留 Pub/Sub 唤醒、网关/MinerU 限流、服务熔断和可选读取缓存。

本次完成代码、离线验证与隔离基础设施验收，未部署或切换现有应用，未修改实际 `.env`、应用数据库、历史会话或上传卷。阶段 18–26 的状态及既有完整验收结论保持不变。Redis Streams 仅作为切换期回滚适配保留，删除须等待真实应用链路验收和稳定观察。

## 实现

- `services/task_dispatch.py`：投递必须显式指定任务范围；论文进程仅发布 `paper_parse/paper` 及对应诊断，后端仅发布 `run` 及对应诊断。Run 清理操作也限定在 Run 投递器，论文进程不会抢占或推迟 Run。
- `services/paper_worker.py`、`services/workers.py`：绑定各自投递范围，每 30 秒输出队列观察日志；原运行与恢复流程不变。
- `config.py`、`.env.example`、根目录 Compose：RabbitMQ 为新部署默认，broker 纳入基础编排，后端与论文 Worker 共享同一份传输及 URL 配置。旧 `compose.rabbitmq.yml` 保留为空兼容入口。
- `maintenance/task_dispatch.py`：`paper` 同时覆盖解析和入库，另有 `paper_parse/paper_ingest/run/all`。默认只读，显式维护标志才重置未消费投递，保留论文任务未来的业务重试时间。
- `services/task_queue_health.py`、`api/health.py`：只读检查 RabbitMQ 连接、工作队列消费者、死信/备用队列深度及 SQL Outbox。原 `dependencies` 保持字符串契约，详情放在顶层 `task_queue`。连接/队列不可用、工作队列无消费者、投递失败或路由隔离使 readiness 降级；死信诊断和排队年龄仅告警，避免单个失败任务阻断健康应用。探针不创建、绑定、消费或删除队列。
- `0020_task_dispatch.py`：隔离验收发现生成索引名在较长 schema 下超过 PostgreSQL 63 字符限制，改用 `op.f` 允许 SQLAlchemy 安全截断；已有短名称保持不变，无应用迁移重放或额外 schema 版本。
- `tests/test_task_dispatch_broker.py`：真实协议验收覆盖全部五条路由；使用有界轮询等待消息到达，避免把 AMQP `basic.get` 的 RPC 超时误当成到达等待。
- 新增 `test_task_queue_health.py`、`test_task_dispatch_postgres.py` 和临时容器验收脚本 `scripts/task_queue_acceptance.py`。

## 切换边界

已有部署在升级代码前必须显式固定原传输。Compose 的传输选择来自根目录环境，而非仅 `backend/.env`。按照 [切换手册](../testing/rabbitmq-cutover.md) 先迁移至 0022、停止相关消费者和投递器、按论文与 Run 分别重置 SQL 投递，再分步切换。不得清空含消息的旧队列，也不得自动重放结果未知的编译或沙箱操作。

验证记录见 [RabbitMQ 收敛验收](../testing/rabbitmq-unification-2026-11-06.md)。
