# 解析流水线离线验证与约 200 MB 样本记录

日期：2026-11-05。实施记录独立保存在 `docs/changes/2026-11-05-bounded-parser.md`。本记录使用约 200 MB 样本，产品上传上限仍为 1 GiB。用户随后明确样本不必固定为 200 MB；后续并发复测见 `rag-concurrency-retest-2026-11-05.md`。

## 定向回归

在 backend 目录执行：

```powershell
python -m pytest tests/test_parser_resources.py tests/test_pdf_process.py tests/test_parser_engine.py tests/test_parser_upload.py tests/test_parser_maintenance.py tests/test_mineru.py tests/test_mineru_ingestion.py tests/test_parser.py tests/test_task_dispatch_broker.py tests/test_verify_ingestion_files.py tests/test_config.py tests/test_ingestion_batching.py tests/test_ingestion_relations.py tests/test_semantic_chunking.py tests/test_chunk_evidence.py tests/test_structured_chunk_evidence.py -q -p no:cacheprovider
```

联合组结果：**132 passed / 4 skipped，80.35 秒**。随后仅补充压缩测试，执行 `python -m pytest tests/test_mineru.py -k compression -q -p no:cacheprovider`，结果 **4 passed / 15 deselected**（3 项新增，1 项与联合组重合）。当前共 **135 项不同测试通过、4 项跳过**，新增测试未改生产代码。

- 两项 RabbitMQ 集成测试缺少独立空 vhost 的 `TEST_TASK_RABBITMQ_URL`。
- 一项 PostgreSQL 关系集成测试缺少独立 `TEST_INGESTION_POSTGRES_URL`。
- 一项目录符号链接测试因 Windows 未授予创建权限跳过。
- 有一条既有 Qdrant 客户端对 HTTP API key 的配置警告；测试不连接真实 Qdrant。

资源 SQL 策略测试显式使用 SQLite 和测试锁替身，只验证持久行的接纳/回收策略，不证明 PostgreSQL advisory lock、隔离级别或多实例事务正确。网络协议测试使用 HTTPX 替身，不消耗真实 MinerU 额度。

覆盖上传容量接纳先于读请求、有界 copy、无 Content-Length 的超限、multipart 元数据膨胀、COMMIT 回应丢失的三种处置、UUID 回收与 CAS、进程超时及运行中磁盘膨胀回收、重复交付、解析/Outbox 交接、乱序合并、双文档四批次重叠、完成快照复用、远端占用预登记、已知 ID 对账、未知提交不重发、429 延期与限流重试、下载超限及 `.part` 清理、资产修复和正式产物哈希、旧 Windows 换行导入、连续页范围、原章节切分及引用证据回归。

其他检查：Python compileall、应用/API/Worker 导入、Alembic PostgreSQL 离线 DDL 生成、Compose YAML 结构、`npx tsc --noEmit --incremental false`、相关 tracked diff whitespace 检查通过。未连接应用数据库执行迁移，未启动或切换普通部署。

## 实际大文件离线采样

样本为包含 64 张独立随机 RGB 图像的有效 PDF，**201,375,245 字节、64 页**；不是填充无效尾部的大文件。SHA-256 为 `cf0e2d7fe7946824c60406736686558793a9dffff3aa9c89faa3960542eeec1b`。

| 路径 | 耗时 | 父进程初始 RSS | 父进程峰值增量 | 父子进程树峰值 RSS |
|---|---:|---:|---:|---:|
| multipart 解析 → 文件 copy/SHA → 原生 PDF inspect | 9.328 秒 | 200.9 MiB | 3.22 MiB | 331.2 MiB |
| 原生 inspect → 直接落盘分批（最终代码复测） | 127.813 秒 | 102.6 MiB | 1.94 MiB | 429.1 MiB |

上传路径实际使用 Request 流、multipart 解析器、共享目录内暂存、1 MiB copy、SHA 和受监督 spawn inspect；数据库接纳、用户认证和 repository/Outbox 为显式替身。检查上传原件完整、临时文件清理。它不是经过 HTTP 服务器和真实认证的集成测试。

预处理生成 **31 个批次**；逐项验证每批不超过 10,000,000 字节和 20 页、页范围从 1 到 64 连续覆盖。使用 `split_only`，未调用真实 Ghostscript；压缩回归使用 subprocess 替身，分别生成真实有效的有收益/正文改变的 PDF，验证接受、拒绝、超时及最多一次。真实 Ghostscript 可执行程序及其资源表现仍需验收。两种采样均每 20 ms 读取 RSS，在本机进程执行，未把宿主限制为 4 核/8 GiB。

精确字节数据分别保存为 `parser-upload-200mb-2026-11-05.json`、`parser-200mb-2026-11-05.json`。复现脚本为 `backend/scripts/parser_upload_probe.py` 和 `backend/scripts/parser_memory_probe.py`。原始样本和输出留在工作区 `test-results/parser-200mb-2026-11-05` 与 `test-results/parser-upload-200mb-2026-11-05`，不纳入应用上传卷。

## 尚未完成的真实验收

本轮离线采样时未检测到运行中的 PostgreSQL/Redis/Qdrant/应用服务，当时仅依据 PATH 检查而未发现 Docker。后续复测发现 `D:\java\Docker\resources\bin\docker.exe` 和可用 Docker Engine，并已启动独立 PostgreSQL/Redis/Qdrant/MCP 测试栈，完成隔离库迁移至 0022；详见后续并发复测记录。此前“环境没有 Docker”的判断不成立。此处保留的离线测量不包含真实 PostgreSQL 多实例竞争和事务故障、RabbitMQ、MinerU 或外部模型。未在普通应用数据库执行迁移、导入或数据切换。

仍须在独立数据库、目录和索引，以有效 PDF（不再固定大小）执行真实 MinerU 与完整入库，核验正文/图片/公式/代码块/跨批章节和引用质量，再做故障与恢复演练。双文档 4 核/8 GiB 下合计 RSS ≤6 GiB 及供应商真实吞吐尚未验收。此次单文件离线结果不能替代这些结论，也不证明 1 GiB 实际负载已验收。
