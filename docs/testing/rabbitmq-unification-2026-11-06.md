# RabbitMQ 收敛验证 — 2026-11-06

> 历史记录：本文结果来自删除 Redis Streams 任务适配之前的代码。当前代码仅支持 RabbitMQ，旧对照脚本已移除或改为 RabbitMQ 单传输入口；当前复现方式见 [清理记录](../changes/2026-11-06-rabbitmq-only.md)。原始结果和源码哈希保持原样。

## 最终结果

**75 个不同用例通过：56 项离线、19 项真实基础设施用例。** 采用定向复验合并证据，不把先前失败的整轮测试标记为通过；各用例最终状态见 [机器可读摘要](rabbitmq-unification-2026-11-06.json)。

| 组 | 最终通过数 | 范围 |
| --- | ---: | --- |
| 队列、Run、论文入口离线回归 | 44 | `test_task_dispatch_broker.py` 的 6 项非集成用例、`test_phase20_queue.py`、`test_parser_upload.py`、`test_mineru_ingestion.py` |
| 新增健康监控 | 12 | 超时、消费者丢失、死信告警、路由隔离、Outbox 故障、HTTP 状态和原字符串响应契约、Compose 配置一致性 |
| 真实 RabbitMQ 4.4.0 | 6 | 五条路由的发布确认、未确认重投、死信，以及精确 topic 绑定和备用路由 |
| 真实 PostgreSQL 16 | 4 | 投递器范围隔离、同会话顺序、发布失败保留意图、解析/入库共同重置与重试时间保护、只读检查 |
| PostgreSQL + RabbitMQ 联合故障演练 | 1 | broker 应用停止时保留投递意图，恢复后补发，同一投递重复通知只消费一次；真实被动探针识别断连与无消费者 |
| 真实 PostgreSQL 编译队列回归 | 8 | 重复投递幂等、创建/快照冲突、取消、中断恢复与未知结果不自动重放；沙箱传输为显式替身 |

默认 Compose 和兼容覆盖文件通过真实 Compose 插件 `config --quiet` 校验；本次修改文件通过内存语法检查，相关 tracked 文件通过 `git diff --check`。最初 `compileall` 写测试目录缓存受到权限限制，随后改用不写磁盘的 `compile()` 检查；功能测试实际执行通过。

## 环境与证据

使用新建、唯一标签的 `postgres:16-alpine` 与 `rabbitmq:4.4.0-management` 容器，端口仅绑定 loopback。PostgreSQL fixture 为每个测试建立 UUID schema，并执行真实 Alembic 迁移至 0022；RabbitMQ 使用独立 vhost。未挂载任何现有应用数据卷。临时容器及其匿名卷均已清理，最终按本任务标签检查无残留。

项目声明的 `aio-pika` 在宿主 Python 中缺失，因此安装到工作区 `test-results/queue-unification/deps` 用于验收，没有修改系统 Python 包。测试目录的 `multidict` 已约束为现有 `aiohttp` 兼容的 `<7` 版本。

离线组命令（从 `backend` 运行）：

```sh
python -m pytest tests/test_task_dispatch_broker.py tests/test_phase20_queue.py tests/test_parser_upload.py tests/test_mineru_ingestion.py -q -m 'not integration' -p no:cacheprovider
python -m pytest tests/test_task_queue_health.py -q -p no:cacheprovider
```

隔离复现入口（从项目根目录运行；需安装项目依赖并提供 Docker）：

```sh
python backend/scripts/task_queue_acceptance.py --report-dir test-results/queue-acceptance
```

可用 `--docker` 指定可执行文件，`--dependency-dir` 指定隔离依赖，`--tests` 限定复验用例。脚本在执行破坏性测试容器清理前核对本轮唯一标签，只删除自身创建的容器和匿名卷。

本轮原始日志/JUnit 位于 `test-results/queue-unification/`：

- `acceptance/`：首次运行，22 通过，1 失败、13 setup 错误。定位到较长 schema 的迁移索引名和备用路由测试到达时序，已修复。
- `acceptance-fixed/`：35 通过，1 故障演练脚本失败。`--rm` 导致停止后容器被删除，其余协议、事务及编译用例通过。
- `acceptance-outage/`：12 项最新健康测试通过；故障复验因容器随机宿主端口变化/就绪条件不足失败。清理脚本已修复，并清理上一轮遗留测试 PostgreSQL。
- `acceptance-outage-fixed/`：唯一剩余故障用例通过，17.46 秒。改用 `rabbitmqctl stop_app/start_app` 保持测试端点，并检查 AMQP listener；没有通过更换生产逻辑或跳过用例掩盖失败。

## 验收限制与后续

- 本轮未执行真实 MinerU、模型、Qdrant、OpenSandbox 或浏览器全链路，不代表完整论文解析检索、研究对话或真实 TeX 编译发布验收完成。
- 没有应用迁移、普通部署、现有队列切换或历史数据清理。阶段 18–26 状态不变。
- 发布确认与 ACK 不提供业务 exactly-once；Run 认领后 ACK 的 SQL/Checkpoint 恢复职责保持原样。
- 真实应用按 [切换手册](rabbitmq-cutover.md) 先切论文，再切 Run。观察稳定后再删除 Redis Streams 任务适配和双传输开关；Redis 的其他职责继续保留。
