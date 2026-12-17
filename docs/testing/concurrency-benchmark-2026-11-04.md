# 应用并发压测（2026-11-04）

使用本机 Docker Desktop 的独立 Compose 项目，Docker VM 有 4 个逻辑 CPU、约 7.76 GiB 内存。API、MCP 和负载客户端各一个进程，通过容器网络发送真实 HTTP；数据库和向量库使用临时数据目录。被测代码来自当时的工作区（基于 `a12a638`，含待提交的任务投递改动），数据库经 Alembic 升级到 `0021_task_routing`。

- **论文列表**：使用真实会话 Cookie 读取 12 篇合成论文，校验返回的条数和 ID。
- **异步 Run 提交**：独立会话组使用不同幂等键；同一会话组每两次请求共享一个幂等键。校验 HTTP 202、Run ID、同会话队列序号和 PostgreSQL 持久投递记录。Worker 关闭，测量只到持久提交。
- **RAG**：用项目 MCP 客户端调用真实 `search_chunks`，包含协议握手、权限校验、工具调用记录、稠密/BM25 检索和融合，检查每次返回 5 条切片及其引用。数据集有 144 个切片；本地 embedding 服务等待 20 ms 后返回固定三维向量，用于测量调用链路，不用于评估检索质量。

压测按 1、4、8、16、32、64 并发分档，每个客户端完成一次请求后再发下一次，单请求超时 8 秒；某组错误率超过 5% 后停止提高该组并发。成功吞吐是成功次数除以该档总耗时；成功延迟和全部请求延迟分别记录，避免把超时排除后误读尾延迟。

三个 API 场景在各档均无错误。论文列表的成功吞吐在各档约为 100–138 请求/秒，但 P95 从单并发的 11.76 ms 升到 64 并发的 1,385.99 ms；增大并发主要增加排队时间。64 并发时，独立会话 128/128 次返回 HTTP 202，并有 128 条持久投递记录；同会话 128/128 次返回 HTTP 202，64 对重复请求的 Run ID 均一致，只留下 64 条 Run 和 64 条持久投递记录。

RAG 在 1、4、8 并发档分别完成 24/24 次检索；16 并发档只有 1/48 次成功，其余 47 次超过客户端的 8 秒期限，未继续测 32 和 64 并发。该档的 PostgreSQL 采样中，有 15 条连接处于 `idle in transaction / ClientRead`，最后一条 SQL 均涉及工具操作记录。MCP 进程的连接池配置为 5 个常驻连接加 10 个溢出连接。[MCP 外层事务](../../backend/app/mcp_tools/server.py#L102) 持有连接等待 [检索处理函数](../../backend/app/mcp_tools/business.py#L86)，后者开启独立会话，并在 [BM25 检索](../../backend/app/services/vector_store.py#L225) 中需要数据库连接。现场采样与这条链路吻合，建议先检查嵌套取连接，再用同样的负载复测。

本次未经过 OpenResty，关闭内部服务限流，也未测任务消费、真实模型、PDF 解析或浏览器端。短时、同机、小语料结果适合比较链路瓶颈，不代表生产容量或持续吞吐。

在仓库根目录用 PowerShell 复测（每次使用全新的隔离项目）：

```powershell
docker build -f deploy/reliability/Dockerfile.concurrency -t paper-assistant-concurrency:local deploy/reliability
docker compose -f deploy/compose.concurrency.yml -p paper-concurrency-check up -d api mcp-tools embedding redis
docker compose -f deploy/compose.concurrency.yml -p paper-concurrency-check run --rm -T --no-deps probe
docker compose -f deploy/compose.concurrency.yml -p paper-concurrency-check down
```

脚本将每档请求数、错误类型、吞吐以及 P50/P95/最大延迟输出为 JSON。[原始测量结果](concurrency-benchmark-2026-11-04.json) · [负载脚本](../../deploy/reliability/concurrency_benchmark.py)。
