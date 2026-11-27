# RAG 并发复测

日期：2026-11-05。结论：检索在 4、8 并发的两轮短测中无错误，16 并发表现不稳定，32 并发大量超时。受控论文入库证明了两篇文档、四个解析批次重叠执行，并完成持久化和索引。不能据此宣布真实 MinerU、外部模型或大文件整体性能验收通过。

## 环境与隔离

- Docker Engine 29.9.2，虚拟机 4 CPU、8,330,498,048 字节内存（约 7.76 GiB）；PostgreSQL 16.15、Qdrant 1.13.2、Redis 7、MCP SDK 1.27.0。
- 使用 `deploy/compose.concurrency.yml`，独立项目 `paper-rag-retest-20261105`；无宿主端口，无应用数据卷；PostgreSQL、Redis、Qdrant 使用临时存储。源代码只读挂载，隔离库实际迁移至 `0022_parser_pipeline`。
- Docker CLI 位于 `D:\java\Docker\resources\bin`，不在 PATH。之前未发现 Docker 的环境判断已更正。
- 基于当前工作树，Git 基点 `a12a638`，工作树有既有未提交改动。原始 JSON 保存关键执行源码 SHA-256。本轮未修改业务代码，未迁移或切换普通应用数据。

## 检索请求并发

链路：真实 MCP HTTP → Run 权限与 operation 记录 → `search_chunks` → Qdrant dense/BM25 → PostgreSQL 就绪状态过滤 → 5 条 chunk 和 5 条 evidence。每次使用新的 tool call ID。

语料沿用基准：12 篇合成论文、144 个 Qdrant point、144 个 BM25 document。该种子直接建立索引，关系表 `app.chunks` 为 0；因此此部分检验搜索与证据返回，不检验关系表 chunk 回读。Embedding 为固定三维向量、20 ms 延迟的本地 HTTP 替身，不调用外部模型，也不执行最终回答生成。

1/4/8/16 并发各运行 15 秒闭环发压（结束后等待在途请求）；32 并发共 64 次。单请求客户端期限 8 秒，错误率超过 5% 停止升档。两轮之间仅重启本测试 MCP 服务以隔离超时积压，数据库和索引不变；64 并发因停止规则未执行。

| 并发 | 第一轮成功/总数 | 第一轮成功 QPS | 第一轮 P95 | 第二轮成功/总数 | 第二轮成功 QPS | 第二轮 P95 |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 49/49 | 3.24 | 415 ms | 65/65 | 4.26 | 276 ms |
| 4 | 78/78 | 5.05 | 958 ms | 80/80 | 5.18 | 919 ms |
| 8 | 72/72 | 4.72 | 2998 ms | 88/88 | 5.61 | 1699 ms |
| 16 | 0/32 | 0 | 8126 ms | 111/111 | 6.83 | 2744 ms |
| 32 | 未执行 | — | — | 6/64 | 0.34 | 8304 ms |

P95 包含失败请求。第二轮 32 并发中 58 次超过客户端期限，错误率 90.62%；不能只看成功请求延迟。16 并发一轮全部失败、一轮全部成功，不能把第二轮峰值 6.83 QPS 解释成稳定容量。4、8 并发通过的是本语料与短时间窗口，尚非持续生产负载证明。

两轮超载后等待 3 秒发起的单次请求仍超时。其后人工查询时 idle transaction 已清空，未测定精确恢复耗时，不能断言永久阻塞或必须重启。

### 瓶颈证据与待修复问题

每 250 ms 采样 PostgreSQL 活动：第一轮 16 并发及第二轮 32 并发均出现最多 15 个与 `tool_operations` 查询关联的 `idle in transaction` 会话。采样总连接峰值 20 包含多个进程与观察者，不等于单进程连接池大小。

源码显示：`app/mcp_tools/server.py::execute_tool` 在外层数据库事务中等待只读业务处理器；`app/mcp_tools/business.py::_search_chunks` 又打开独立 session；`app/db.py` 的普通连接池为 5 + 10 overflow。外层占用与内层申请竞争同一进程连接池，与实测饱和现象一致，是优先修复方向；本轮没有通过改事务边界的对照实验证明唯一根因。

Docker stats 留存 48 组采样，所采六个服务容器内存用量之和峰值约 758.33 MiB。该值不是进程 RSS，不包含发压容器，不能替代大文件 API/解析进程 RSS 验收。

## 论文入库并发

使用全新隔离库、真实 PostgreSQL/Redis/Qdrant、真实 Outbox/队列消费者、资源租约、spawn PDF 预处理、产物落盘及后续 enrich/persist/index。Worker 在测试进程内运行真实入口。上传调用服务接口，未覆盖上传 HTTP/认证，也未验证多个 Worker 实例的竞争。

两份有效 PDF 各 3 页、1754 字节。为让小样本产生两个批次，仅在测试进程把单批页数设为 2，采用 `split_only`；业务默认 20 页与 1 GiB 上传上限保持原样。其他文档、进程、批次及工作空间额度沿用默认值。

MinerU 使用显式 HTTPX MockTransport：POST 等到四次提交重叠才返回，随后经历 waiting-file、异步文件流 PUT、状态查询、Markdown 下载。聊天模型使用本地 OpenAI 兼容 HTTP 服务返回确定性 JSON，Embedding 沿用 20 ms HTTP 替身。未请求真实供应商。

| 检查 | 结果 |
|---|---|
| 本地 PDF 子进程租约峰值 | 2 |
| 解析文档租约峰值 | 2 |
| 远端批次租约峰值 | 4，且四次 POST 确实重叠 |
| 四次提交相对时间 | 26.962、37.010、47.113、57.151 秒 |
| 批次 PDF 上传/解析完成 | 4/4 上传、4/4 done |
| 文档最终状态 | 2/2 ready |
| 持久化 chunk | 每篇 4 个，共 8 个，全部含预期上下文 |
| 检索回查 | 两篇分别按 paper_id 检索成功 |
| 额度回收 | 2 个 admission 均 released，执行租约剩余 0 |
| 测试总耗时 | 67.806 秒 |

约 10 秒的提交间隔符合 Redis 共享提交限速 6 次/分钟、突发 1 次。POST 屏障用于证明并发重叠，总耗时不能作为真实 MinerU 吞吐或加速倍数。

首次运行出现 enrich TypeError；当时测试脚本以函数替换 `httpx.AsyncClient`。改为兼容类型检查的子类后，在重建的隔离库中通过；首次失败结果单独保留，不计入业务容量结论。首轮未捕获具体 enrich 异常栈，不能把它作为业务缺陷证据。

两轮均发现真实应用监控缺陷：`app/services/parser_observability.py::emit_snapshot` 对 PostgreSQL `sum(BigInteger)` 返回的 Decimal 直接 `json.dumps`，触发 `TypeError: Object of type Decimal is not JSON serializable`。Worker 捕获异常后持续重试，约每两秒报错；本次仍完成入库，但容量日志功能未通过，尚未修复。完整记录保存在第二轮日志。

## 产物、复现与未测范围

- 检索原始结果及资源采样：`rag-concurrency-retest-2026-11-05.json`。
- 入库首轮失败：`ingestion-concurrency-retest-2026-11-05.json`。
- 入库修正测试脚本后的结果、租约时间线与回收核验：`ingestion-concurrency-retest-2026-11-05-v2.json`；stderr：同名 `.log`。
- 清理核验：`rag-concurrency-retest-cleanup-2026-11-05.json`。本次容器和网络已全部移除，应用数据未触及。
- 脚本：`deploy/reliability/rag_retest.py`、`run_rag_retest.py`、`ingestion_retest.py`、`ingestion_model_fixture.py`；依赖现有 `concurrency_benchmark.py`、`performance_reliability.py` 及隔离 Compose。

检索复现：启动专用 Compose 项目，执行 probe 中 `python /acceptance/rag_retest.py prepare`，再运行宿主 `python deploy/reliability/run_rag_retest.py`。脚本拒绝覆盖既有检索结果；复跑须使用新的结果路径。入库需全新隔离库和 seed，再在同一网络启动名为 `paper-rag-retest-20261105-model-fixture` 的 probe，命令 `python /acceptance/ingestion_model_fixture.py`；随后执行另一 probe 中的 `python /acceptance/ingestion_retest.py`。固定项目/容器名称为防误操作约束，不能直接指向普通应用项目。

真实 MinerU/模型吞吐、完整问答生成、长时间稳定性、多实例抢占、RabbitMQ、故障恢复、复杂图表/公式质量及大文件双文档 RSS 均未在此轮验收。小样本测试不替代既有约 200 MB 离线内存结果，也不证明 1 GiB 实际负载通过。本轮仅更新测试工具与证据，未更改业务容量或应用部署。

新增四个脚本的语法及行尾空白检查通过。整个工作树的 `git diff --check` 未通过，原因是本轮未修改的 `backend/app/agent/service.py:39` 存在行尾空白；未顺带修改其他工作。
