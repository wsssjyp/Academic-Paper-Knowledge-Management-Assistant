# MinerU 解析与章节切片实施记录

日期：2026-10-30。

状态：代码实施与离线定向回归已落地；真实验收仅完成合成样本的 MinerU/模型冒烟，尚不满足计划完成标准。未清空论文库，未进行应用部署或数据切换，阶段 18–26 状态保持不变。

## 已实施

- 论文上传只校验 PDF、计算原文件 SHA-256、保存原件、创建稳定文档 ID 和上传记录并入队，保持 202 契约。项目材料入口不变。
- 新增 `services/mineru.py`：Ghostscript 显式参数压缩及页数、尺寸、文本层验证；失败或无收益时使用原文件；连续页拆分同时满足 10,000,000 字节和 20 页限制；单页超限明确失败。
- 解析 manifest 原子持久化策略、压缩参数/版本、原件及批次哈希、顺序、任务 ID、期限、错误类型和下载产物；已知任务恢复查询、已完成批次与图片校验复用，结果未知的提交不自动重发。GET/下载暂时错误最多三次重试并遵守 Retry-After。
- 新增 `services/semantic_chunking.py`：Markdown AST 章节树、段落聚合、列表/代码/块公式、表格行切片和图文显式编号关联；参考文献子树不索引，其后独立附录仍可索引；新页码为空。原始 Markdown 保留在批次产物和图表 metadata。
- 正文目标 3000、硬上限 6000 字符，无固定重叠；超限块记录分片关系，保留前后切片 ID。无可描述文本的图片仅保留资产，不伪造视觉说明。
- 逐切片生成并缓存不超过 120 字的主题前缀；格式无效最多修正一次；统一证据文本超过 8000 字符明确失败，不截断。
- Postgres 使用现有 chunks.metadata JSONB 保存扩展元数据，无需新增表迁移。切片主键含解析修订；Qdrant、dense/BM25、RRF、MCP 搜索与回读保留原文、前缀、章节和图表信息。
- 新增受登录权限约束的 `/api/v2/papers/{paper_id}/assets/{asset_id}`，仅服务本地受限栅格图片类型；不渲染供应商 HTML。
- 后台外部解析/前缀/标签提取位于数据库事务外；索引阶段在外部服务调用前提交数据库工作。入库同一文档使用共享文件系统锁；启动时重新投递中断的 queued/processing 上传。已删除来源的旧队列消息直接忽略。
- Dockerfile 增加 Ghostscript；配置和 `.env.example` 补齐独立的上传上限、供应商上限、预处理策略和切片预算。

## 验证证据

联合定向回归命令（实施期间首次汇总）：

```powershell
cd backend
python -m pytest tests/test_mineru_ingestion.py tests/test_mineru.py tests/test_semantic_chunking.py tests/test_structured_chunk_evidence.py tests/test_chunk_evidence.py tests/test_parser.py tests/test_tag_extraction.py tests/test_mcp_protocol.py -q
```

结果：74 passed。随后针对更新后的 MinerU、结构切片、入库与证据模块运行 44 项回归全部通过（包含新增公式和精确 OSS 域名测试）；再新增资产路径/来源校验及同文档锁测试，入库模块 5 项全部通过。按最终测试集合计 82 项已通过。`git diff --check` 通过。

真实隔离冒烟使用 `scripts/verify_mineru_smoke.py` 生成的一页英文合成 PDF；未写应用 Postgres、Qdrant 或正式上传目录。首次获得 task_id 后，实际签名地址主机 `mineru.oss-cn-shanghai.aliyuncs.com` 被校验拦截；加入该精确主机（没有放开整个 aliyuncs.com）后，通过 `--resume` 继续原任务，完成签名 PUT、状态轮询、Markdown 下载、两条切片和真实模型前缀生成，耗时 21.12 秒。

本机隔离产物：`C:/Users/easter/AppData/Local/Temp/paper-mineru-smoke-20261030/result.json`。manifest 含临时签名地址，不复制进仓库。此证据只证明小样本协议与模型路径可用，不证明论文版式与图表质量。

官方参数核对：[MinerU 文档](https://mineru.net/apiManage/docs)、[Ghostscript pdfwrite 文档](https://ghostscript.readthedocs.io/en/latest/VectorDevices.html)。轻量 API 对表格/公式的概述与参数表仍不一致，代码显式开启，但能力必须通过真实论文验收。

## 尚未执行

- 真实双栏、扫描、复杂公式、细小图表、多图、超过 20 页及超过 10 MB 样本矩阵。
- Ghostscript 真实压缩质量与直接拆分的隔离对照；当前环境 PATH 未发现 Ghostscript，镜像依赖尚未构建验收。
- 真实 PostgreSQL/Qdrant 入库、混合检索和引用回读，以及应用完整上传链路验收。协议回归中的真实 HTTP MCP server 使用隔离测试依赖，不等于应用环境全链路通过。
- 旧论文库清理。验收前保持全部既有数据；清理时必须暂停上传与消费，固定清单并持久记录进度，仅清理论文库表、PDF/解析资产和论文向量/BM25，不操作项目材料、会话、笔记、正文和记忆索引。

## 已知约束

- 同文档消费锁依赖各进程共享 upload_dir 文件系统；解析并发配置在单进程内生效，跨实例部署须统一消费并发。
- 持久批次期限跨重启保留，过期任务明确失败；不会自动重置期限或重新提交。失败产物可供人工核查和定向恢复。
- 供应商产物仅允许已确认的官方/CDN 主机与精确 OSS 主机；新增域名会明确失败，需要核对后加入。
- 本次实现保留旧 parser 函数用于现有材料/维护兼容，但论文上传和入库已切换 MinerU，无正文解析 fallback。
