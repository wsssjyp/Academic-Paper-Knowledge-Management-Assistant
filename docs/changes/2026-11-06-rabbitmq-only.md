# 任务传输固定为 RabbitMQ（2026-11-06）

按用户要求删除可由 RabbitMQ 替代的 Redis Streams 任务实现。论文解析、入库、普通 Run、编译及上下文任务都使用现有 RabbitMQ 路由；PostgreSQL outbox、状态机、恢复守卫和 Checkpoint 保持事实源职责。

## 代码与配置

- 删除 `backend/app/services/redis_streams.py`。移除任务分发器中的 Redis 发布/消费分支、传输选择器、Stream 名称映射及 Redis 专用消费参数。
- backend 和 paper-worker 固定启动 RabbitMQ 路由消费者，保留发布确认、ACK、重投、死信、未路由隔离及按职责范围的 SQL 恢复。
- 删除 `PAPER_QUEUE_TRANSPORT`、`AGENT_RUN_QUEUE_TRANSPORT`、`PAPER_INGESTION_STREAM`、`PAPER_PARSING_STREAM`、`AGENT_RUN_STREAM`、`AGENT_RUN_CONSUMER_GROUP` 配置及 Compose 插值。
- SSE 使用独立 `RUN_EVENT_WAKEUP_CHANNEL`，默认仍为 `agent_run:events:wakeup:v1`。Redis Pub/Sub、Checkpoint 缓存、限流和熔断继续使用 Redis。旧部署如曾自定义 Run stream 前缀，部署时需显式配置原唤醒频道。
- 旧阶段维护工具不再连接、探测或删除 Redis Streams；保留已有清理范围、维护凭证及 PostgreSQL Checkpoint/Store/文件安全检查，不引入 RabbitMQ 队列清空操作。
- 删除 Redis 专用测试，将编译测试改为核对事务内持久准入、授权及幂等复用；保留 SSE 归属和断线续传测试。

## 性能脚本与历史数据

删除旧 `run_ingestion_ab.py`；双传输对照脚本改为 RabbitMQ 单传输入口，探针不再动态加载旧 Redis 模块或启动 Redis 消费者。保留只读 Redis key 类型检查，用于发现任务流意外创建。

当前入口（从项目根目录运行，使用新输出目录）：

```sh
python deploy/reliability/run_rabbitmq_ingestion_benchmark.py --work test-results/rabbitmq-ingestion-repeat --output docs/testing/rabbitmq-ingestion-repeat.json
python deploy/reliability/run_rabbitmq_application_benchmark.py --work test-results/rabbitmq-application-repeat --output docs/testing/rabbitmq-application-repeat.json
```

入库入口仍使用 README 的两份 80 页 PDF，执行两轮 30 秒等待及一轮零等待场景；应用入口保留实际 Run、API、SSE、重启及 Redis/RabbitMQ 停机检查。

此前 Redis/RabbitMQ 对照报告标注为历史结果，原始 JSON、源码哈希和日志未改写；当前代码无法复现 Redis 对照侧，需使用当时源码快照。本轮验证脚本语法和 CLI 入口，未重新执行完整性能负载，也未把旧性能数值登记为本次修改后的新结果。

## 验证

- 首轮离线定向回归：132 通过、7 跳过、1 失败。失败项是旧维护测试仍要求 Redis 预检；现已改为验证 Checkpoint 不可用时，在任何外部删除及 SQL 删除前停止。
- 修复后的维护回归：26 通过、1 跳过；主机不允许创建符号链接，相关路径包含性检查未执行，未登记为验证通过。
- 独立 PostgreSQL 16 / RabbitMQ 4.4.0 真实容器回归：35 通过，覆盖五类路由、确认、重投、死信、备用路由、SQL 意图、broker 故障和编译恢复。两个本轮容器及匿名卷已清理。
- 上述结果去重后共 **152 项通过**；离线跳过的 broker 用例已由真实容器回归补测。原始 JUnit、日志和清理结果位于 `test-results/rabbitmq-only/`，初次失败记录保留。
- `backend/app`、当前 `deploy/reliability`、配置示例和 Compose 中不再引用删除的模块或任务 Stream 配置，不再包含 Redis Streams 命令；SSE 流与 Redis Pub/Sub 保留。
- 相关源码 AST 语法和两个新 CLI 的 `--help` 检查通过。真实 MCP/Sandbox 验收未执行；SSE 真实 MCP 测试只检查收集，不记为执行通过。

## 部署边界

当前版本必须配置可用的 `RABBITMQ_URL`，无 Redis 任务传输回退。已有部署在停止旧生产者和消费者的维护窗口中，通过 PostgreSQL 投递记录恢复任务，见 [切换手册](../testing/rabbitmq-cutover.md)。代码删除没有运行应用迁移、清理旧 Stream、部署应用或切换既有数据；各阶段验收状态不变。
