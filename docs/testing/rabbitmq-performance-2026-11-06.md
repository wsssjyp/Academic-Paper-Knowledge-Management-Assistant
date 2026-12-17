# Redis Streams / RabbitMQ 同代码性能对照（2026-11-06）

> 历史记录：本文结果来自删除 Redis Streams 任务适配之前的代码。当前代码仅支持 RabbitMQ，旧对照脚本已移除或改为 RabbitMQ 单传输入口；当前复现方式见 [清理记录](../changes/2026-11-06-rabbitmq-only.md)。原始结果和源码哈希保持原样。

本轮按 README 的论文入库和持续请求负载，在当前代码上对比两种任务传输。没有切换普通应用、修改 `.env`、使用既有数据库或清理历史数据。

## 环境与口径

- Docker Desktop：4 CPU、8,330,498,048 bytes 内存；PostgreSQL 16、Redis 7、RabbitMQ 4.4.0 management、Qdrant 1.13.2，均为真实服务。
- 每个入库轮次和每种应用测试使用独立随机 Compose 项目、数据库、网络及 tmpfs，无宿主端口和应用数据卷。Redis 对照不启动 RabbitMQ；RabbitMQ 仍保留 Redis 的非任务职责。
- 使用同一缓存后端镜像和挂载源码。两种传输共用相同业务实现、数据库事务 outbox、解析参数及测试输入；不同于 11 月 5 日的“旧代码 / 新代码”对照。
- MinerU、聊天模型和 Embedding 使用固定响应替身。这里测量受控负载，不代表真实供应商延迟、模型能力或生产容量。
- 指标为墙钟耗时；RSS 为被测入库 Python 父进程或进程树峰值，20 ms 采样，不包含数据库、消息服务、Qdrant 和模型替身容器。

## README 同款论文入库

复用 `test-results/ingestion-ab-2026-11-05/samples/` 两份 80 页 PDF，分别为 15,784,394 / 15,784,409 bytes。SHA-256：

- `source-0.pdf`：`f4845f756b2f61b558b97b4375e2ca0a080e1147629574a2f8c4dc35c03a0543`
- `source-1.pdf`：`688565625be49155683e1b7858f88913f6d8fc27f617bbe1addb045e1412784a`

每篇 4 批、每批 20 页，共 8 批和 16 个 chunk。保留每分钟 6 次提交、每秒 2 次状态查询、最多两文档各两批在途、`split_only` 和 spawn 子进程预处理。计时从服务层接受文件开始，到两篇均 ready；不包含上传 HTTP/认证、网关和容器启动。

30 秒远端等待组采用 Redis → RabbitMQ → RabbitMQ → Redis 顺序；零等待组各一轮。所有消费者均在两份文件接收完成后启动。

| 场景 / 轮次 | Redis Streams | RabbitMQ |
| --- | ---: | ---: |
| 每批等待 30 秒，第一轮 | 133.209 s | 128.892 s |
| 每批等待 30 秒，第二轮 | 129.507 s | 127.286 s |
| 等待组平均 | 131.358 s | 128.089 s |
| 远端立即完成，各一轮 | 98.645 s | 100.904 s |
| 等待组父进程峰值范围 | 302.43–315.90 MiB | 307.35–317.64 MiB |
| 等待组进程树峰值范围 | 763.29–764.46 MiB | 763.20–765.98 MiB |
| 零等待组进程树峰值 | 765.23 MiB | 765.63 MiB |

RabbitMQ 在等待组平均少 2.49%，零等待组多 2.29%。样本量小，不能据此宣称有稳定的性能提升或回退。当前限速、轮询和预处理占据主要时间，换消息传输没有消除这些等待。

六轮校验全部通过：

- 两篇论文 ready、160 个页面标记各出现一次；8 个远端批次完成。
- 输入、全文、chunk 及 metadata 哈希在六轮完全一致；真实 Qdrant 混合检索回查通过。
- 每轮四个 SQL dispatch 均已消费；两个 admission 释放、无残留 lease。
- RabbitMQ 三轮的论文任务 Redis key 类型均为 `none`，未使用 Redis Streams fallback；论文工作队列、死信和未路由队列剩余消息为 0，消费者在线。

入库原始证据：[JSON（含源码哈希、时间线、RSS 样本、队列和清理结果）](queue-transport-ingestion-2026-11-06.json)。逐轮日志及固定输入位于 `test-results/queue-transport-performance-2026-11-06/`。

## 实际 Run 消费与完成

每种传输各 128 个独立会话 Run，使用真实 `ConversationRepository`、事务 outbox、消费者、`RunManager`、LangGraph 及 PostgreSQL Saver/Store。模型为进程内固定响应，单次等待 20 ms，不调用真实模型；工具注册表为空、未挂载生产 middleware，不包含业务工具、长期记忆治理或沙箱工作负载。

两侧普通 Run 都限制为六路并发。RabbitMQ 沿用普通 lane 的默认六路；Redis 显式启动六个消费者以匹配，未采用生产 Redis 回退配置中的八路。先接收全部任务，再每两秒调用生产 `publish_due`，从第一项创建前计时至 128 项都交付，包含批量建单时间，不含进程启动和 Saver 初始化。

| 指标 | Redis Streams | RabbitMQ |
| --- | ---: | ---: |
| 完成且交付 | 128 / 128 | 128 / 128 |
| 总耗时 | 51.974 s | 55.187 s |
| 完成吞吐 | 2.46 Run/s | 2.32 Run/s |
| 创建到交付 p50 | 30.02 s | 32.06 s |
| 创建到交付 p95 | 48.89 s | 51.94 s |
| 初始意图创建到认领 p95 | 47.75 s | 50.24 s |
| 模型调用 / 终态 Checkpoint 回读验证 | 128 / 128 | 128 / 128 |
| 已消费历史调度意图 | 144 | 144 |
| 其中协调器补建并清理 | 16 | 16 |
| Redis Run stream 类型 | `stream` | `none` |

本次 RabbitMQ 批次耗时多 6.18%，完成吞吐低约 5.7%。每种只有一批，不能据此判定稳定回退幅度；也不能把这些数字当作裸 broker 的消息吞吐。p95 包含 128 项积压排队，固定 20 ms 模型响应不等于单个 Run 的整体耗时。两侧无重复模型调用、无失败 Run，终态 Checkpoint 的会话身份逐个核对；这里的 128 是验证过的会话数，不是全部 checkpoint 行数。

## README 持续 API 请求与故障

继续复用原 `performance_reliability.py`：真实 HTTP、PostgreSQL、MCP、Qdrant，12 篇合成论文 / 144 个 chunk，固定响应 Embedding；每档闭环发压 15 秒，单请求限时 8 秒。QPS 的分母包含最后请求排空时间，p95 包含失败/超时。两种传输各测一次，按 Redis → RabbitMQ 顺序，不能排除次序与系统波动影响。

**这部分按原 README 口径关闭 Worker，只测查询与持久准入，不测队列发布或消费。** 真实 Run 完成性能已在上一节独立测量；本节的 QPS 差异不能直接归因于消息传输。应用测试数据库还保留了上一节同量的 128 个已完成 Run，两侧起始条件一致。

| 负载 / 并发 | Redis 成功 QPS / 全请求 p95 | RabbitMQ 成功 QPS / 全请求 p95 |
| --- | ---: | ---: |
| 论文列表 / 1 | 92.76 / 12.27 ms | 88.80 / 13.30 ms |
| 论文列表 / 16 | 140.27 / 123.84 ms | 129.43 / 153.33 ms |
| 论文列表 / 64 | 109.87 / 3879.52 ms | 102.67 / 2804.13 ms |
| Run 持久准入 / 16 | 66.27 / 304.14 ms | 58.50 / 353.16 ms |
| Run 持久准入 / 64 | 63.46 / 2604.91 ms | 58.17 / 2772.96 ms |

Run 请求两侧均无失败：Redis 成功 2006 个、RabbitMQ 成功 1822 个，逐 ID 验证 Run 和未消费 outbox 全量存在。64 并发论文列表有失败：Redis 1/1691（`ReadError`，0.06%）；RabbitMQ 2/1597（`RemoteProtocolError` 和 8 秒超时各一次，0.13%）。其余论文列表档位均成功，不能把本轮写成“全压测零错误”。

功能与故障检查两侧通过：

- 跨用户访问 404，匿名/失效会话 401；MCP 交叉用户只读检索被拒绝。
- 32 并发、64 次同键提交只产生一个 Run 和一个待消费意图；异输入同键返回 409。
- SSE 205 个事件，断开后从 97 续传 108 个，无缺失、重复或漏终态；回滚事件不可见。
- API + MCP 硬重启后仍为原 Run ID、原 outbox 和 108 个恢复事件；从发起重启到完成验证分别为 13.668 / 14.915 秒，含探针进程启动，不等于精确服务中断时长。
- Redis 停机时论文列表 200、Run 接收 202、健康 503；两侧各 5/5 个 SSE 经数据库轮询送达。Redis 恢复后原 Run 幂等命中，10/10 个 SSE 通过。
- RabbitMQ 组额外执行 `stop_app/start_app`：停机时 HTTP 读取 200、Run 接收 202、outbox 持久存在且健康显示 broker 不可用；SSE 经仍在线的 Redis 正常送达。恢复后同键仍返回原 Run，无新增待消费意图。这是在关闭 Worker 条件下的准入恢复检查，不是带载消费者恢复吞吐测试。

| SSE 从事务提交到 HTTP 接收 p95 | Redis 对照 | RabbitMQ 组 |
| --- | ---: | ---: |
| Redis 停机，数据库轮询，5 个样本 | 472.16 ms | 499.71 ms |
| Redis 恢复，10 个样本 | 7.55 ms | 7.99 ms |
| RabbitMQ 停机、Redis 在线，5 个样本 | — | 7.38 ms |

SSE 唤醒仍使用 Redis Pub/Sub，它不属于本次替换的 Redis Streams 任务队列。没有把 SSE/缓存等职责迁到 RabbitMQ。

**就绪口径：** 准入发压刻意关闭 Worker；RabbitMQ 检查因此正确返回 `503 / no_consumers`。测试仅在 PostgreSQL、Redis、Qdrant、MCP 全部正常且唯一队列问题为缺少消费者时继续，保留原始 503，并未改写成正常。重启报告里的 `api_and_mcp_ready=false` 沿用旧脚本的整体健康判断；核心依赖恢复单独记录为 true。此组不证明生产完整就绪通过。

应用原始证据：[最终 JSON](queue-transport-application-2026-11-06-v3.json)；逐阶段 stdout/stderr 与服务日志在 `test-results/queue-application-performance-2026-11-06-v3/`。

## RAG 对照观察

同样复用 README 的真实 MCP 混合检索，每次要求返回 5 条证据。并发 1 / 4 / 8 各持续 15 秒；16 并发是固定 32 个请求，不是 15 秒持续测试。本轮不继续压到 32 并发。

| 并发 | Redis 成功 QPS / p95 / 失败 | RabbitMQ 成功 QPS / p95 / 失败 |
| --- | ---: | ---: |
| 1 | 4.41 / 239.71 ms / 0 | 4.30 / 255.82 ms / 0 |
| 4 | 5.30 / 877.86 ms / 0 | 5.30 / 909.19 ms / 0 |
| 8 | 5.95 / 1692.30 ms / 0 | 5.42 / 1684.37 ms / 0 |
| 16，固定 32 次 | 0.06 / 8064.86 ms / 31 | 6.11 / 2951.34 ms / 0 |

16 并发的结果差异很大：Redis 对照 31/32 超时，RabbitMQ 组 32/32 成功；`tool_operations` 相关 `idle in transaction` 峰值分别为 15 / 13。两侧低并发吞吐接近，这条检索路径不使用任务队列，不能将此次高并发差异视为 RabbitMQ 修复了 RAG。只有各一次、前序累计请求量也不同，需独立重复检索验收才能评估稳定容量；本轮保留差异，不覆盖旧的瓶颈记录。

## 结论与清理

论文入库内容一致、实际 Run 均完成且无重复模型调用；受控论文负载未见稳定提速，实际 Run 单批耗时反而多约 6.2%。统一 RabbitMQ 的理由仍是任务传输与治理统一，本轮没有证据支持“换 broker 即可提升项目整体吞吐”。API 准入和 RAG 都需要按其自身路径评估，不能用准入 QPS 代替实际执行能力。

六轮入库、两种应用对照和两次失败探针的随机测试项目均已清理；JSON 中记录的剩余容器数均为 0，结束后复核无本轮测试容器。普通应用容器、数据、配置和阶段状态均未切换。

## 已知问题与范围

既有 `parser_observability` 容量快照仍出现 `TypeError: Object of type Decimal is not JSON serializable`。两种传输都有，未导致本次入库失败；这意味着解析容量的周期 JSON 日志不完整。本轮不修改业务实现来改变对照条件。

首次 RabbitMQ 启动编排获取到空容器 ID，未进入入库；修正为查询全部容器并保存启动失败日志后，仅重试未完成轮次，已完成的 Redis 数据保留。该失败及所有清理记录保存在 JSON 中。Run 测试脚本首次字段名错误，在业务执行前失败；修正脚本后使用全新项目重测，首次证据保留。

Run 测试第二次因“一 Run 必须只有一条历史 dispatch”的断言退出。代码的协调器可能基于认领前的 queued 快照补建调度意图；唯一约束只限定未消费意图。最终测试改为逐 Run 核对一次模型执行、完成交付及持久 Checkpoint，另外要求终态清理后所有调度意图均已消费，并单独报告额外意图数量，不把协调记录直接等同于重复业务执行。前两轮失败证据分别保存在 `queue-transport-application-2026-11-06.json`、`queue-transport-application-2026-11-06-v2.json` 及对应 `test-results/` 目录；不纳入性能对比。

本轮结果不等于真实 MinerU/模型、沙箱编译、普通应用切换或长时间稳定性验收；阶段状态保持不变。

## 复现

从项目根目录运行；需要本地 `paper-assistant-concurrency:local` 镜像、依赖服务镜像、上述 PDF 固定输入及 Docker。每次使用新输出路径。

```sh
python deploy/reliability/run_queue_transport_benchmark.py --work test-results/queue-ingestion-repeat --output docs/testing/queue-ingestion-repeat.json
python deploy/reliability/run_queue_application_benchmark.py --work test-results/queue-application-repeat --output docs/testing/queue-application-repeat.json
```

可用 `PERFREL_DOCKER`、`PERFREL_COMPOSE` 指定可执行文件路径。入库脚本仅在源码哈希一致时允许 `--resume` 保留已完成轮次；失败工作负载需另用新路径。脚本只对自身随机 Compose 项目注入故障，并核对标签及清理后的容器列表。
