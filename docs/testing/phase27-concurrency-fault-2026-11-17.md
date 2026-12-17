# GraphRAG 并发与故障验收

2026-11-17，使用本机隔离 PostgreSQL 16、RabbitMQ 4.4、Neo4j 5.26、Qdrant 1.13.2。容器虚拟机分配 4 个逻辑 CPU、约 7.76 GiB 内存。宿主为 AMD Ryzen 7 4800H。

压测使用 32 篇合成论文，每篇一个片段和一个带引句的改进断言。真实 Qdrant 混合检索与 Neo4j 扩展使用固定测试向量，排除外部供应商波动。预热后分别以并发 1、5 执行各 20 次检索。耗时从请求获得并发槽开始，覆盖 PostgreSQL、Qdrant、Neo4j 的检索过程。同步测试一次提交 32 个 Outbox 任务，测量登记到消费完成的耗时。

故障演练使用真正的容器暂停和 Worker 进程终止。第一项暂停 Neo4j 后验证检索降级和同步重试，再恢复 Neo4j 并进行对账。第二项在 Neo4j 提交、SQL 确认和 RabbitMQ ACK 之前终止 Worker，启动替代 Worker，验证 RabbitMQ 重投以及幂等重建。

## 实测结果

| 并发数 | 请求数 | 整体检索 p95 | 图检索增量 p95 | 降级次数 |
|---|---:|---:|---:|---:|
| 1 | 20 | 125 ms | 47 ms | 0 |
| 5 | 20 | 421 ms | 250 ms | 0 |

32 个同步任务全部处理，初始积压 32，端到端同步 p95 为 8.81 秒。两档并发均低于整体 3 秒、图增量 1.5 秒门槛，同步低于 60 秒门槛。

- Neo4j 暂停时，检索在约 1.50 秒后返回原混合检索结果并标记降级。同步失败写入了持久重试。Neo4j 恢复后约 10.83 秒完成积压，包含剩余的退避等待，对账无差异。
- Worker 在图提交后、SQL 确认前被强制终止。替代 Worker 启动后约 234 毫秒处理 RabbitMQ 重投，测试期间没有重新发布该 Outbox 任务。SQL 确认的是同一个任务，Neo4j 仍只有一篇论文和一条有效断言。
- 最终 Outbox 待处理数为 0。测试整体通过，逐请求输出见 [原始 JSON](phase27-concurrency-fault-2026-11-17.json)。

复测脚本为 `backend/tests/test_graph_fault_live.py`。使用临时 PostgreSQL 数据库 `phase27_test`、Qdrant collection `phase27_fault` 和只绑定本机的端口。Neo4j 容器名必须为 `phase27-fault-neo`，脚本会确认配置的 Bolt 地址匹配该容器端口后才执行暂停。迁移至 head 后设置 `GRAPH_RAG_MODE=on`、`GRAPH_READ_GENERATION=legacy`、`PHASE27_FAULT_LIVE=1`、`PHASE27_FAULT_DOCKER` 和 `PHASE27_FAULT_REPORT`，从 backend 运行 `python -m pytest tests/test_graph_fault_live.py -q`。

本次覆盖小规模、两档并发和两类故障。线上容量、长时间积压及外部模型在并发下的行为需要单独验证。正式质量结果仍不支持启用，当前应用保持原配置。
