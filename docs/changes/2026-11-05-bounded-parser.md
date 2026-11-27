# 有界论文解析改造实施记录

2026-11-05。按用户批准的解析层计划实施，验收样本调整为约 200 MB；功能上限仍为 1 GiB。此记录描述代码，不代表真实环境验收通过。阶段 18–26 的状态与既有验收结论不变。

## 已实施

- 认证及 PostgreSQL 容量接纳先于 multipart 读取；请求、文件及 multipart 元数据分别限额。上传以 1 MiB 缓冲落盘、计算原始 SHA-256，保持 multipart/202；中断、磁盘满及容量错误明确返回。所有暂存位于共享上传卷。
- 原件新路径为 `upload_id.pdf`，论文身份保持原始 SHA-256。遗弃上传经持久 fencing 后回收 UUID 原件和 `.part`，保留旧历史哈希文件。COMMIT 结果不明时先回查；无法确认则保留文件与额度，防止删除已入队原件。
- 原生 PDF 检查、Ghostscript 校验及分批在受监督 spawn 进程中执行；独立打开文件、逐页串行。文件直接保存到磁盘；最多一次压缩，失败或无收益回用原件。超时、RSS、工作空间、取消和父进程退出触发进程树回收。
- 新增 `parse_admissions / parse_leases / parse_batches` 和 `0022_parser_pipeline` 迁移。PostgreSQL 原子接纳与心跳租约管控多实例额度；依赖故障返回 503，生产不降级为本地额度。未知远端提交保留占用；明确终态用补偿流程释放。
- 独立 `paper_parse` 队列和 `python -m app.services.paper_worker` 入口；API 停用原论文消费者，保留 Agent 后台任务。原 `paper` 队列仅继续 enrich → persist → index。任务/阶段/Outbox 事务交接成功后才确认消息。
- 文档内固定消费者、最多四个待执行批次；部署共享远端额度与 Redis 令牌桶。全部批次清单先持久化；首次新提交前预登记旧远端任务占用。恢复发现未知提交即禁止新提交，已知任务继续对账。版本与租约双重检查阻止过期写入。
- 复用 HTTPX 客户端、异步文件流上传；响应和下载流式限额，`.part` 校验后原子改名。保留 URL 白名单和跳转校验；每批绝对期限覆盖慢速传输，安全查询重试重新取得共享速率并持久化延期。
- `ParseArtifact` 替代全文 outputs 列表，按序增量合并 Markdown。引用携带清单、批次、图片及合并正文校验值；仅在下游读取受限全文。沿用既有边界标题规则与切分身份，不添加重叠页。
- 兼容旧快照和 manifest，包括 Windows 文本模式的换行校验；完成产物复用、已知 ID 续查、未知提交禁止重发。完成后释放可重建 PDF/raw/part 中间件，保留原件及正式资产。
- 论文接口及前端增加批次进度、错误码和 1 GiB 说明。Nginx 仅论文上传入口放宽到 1025m、关闭请求缓冲、120 秒上传空闲期限。Compose 的 API 和 paper Worker 各 2 CPU/4 GiB，默认一个论文 Worker。
- 日志记录排队时长、阶段耗时、原生进程 RSS、资源拒绝、429 与重试。Worker 每 30 秒输出持久容量、预留/已用磁盘、活跃文档/批次及未知提交统计，不输出正文、内部路径或签名 URL。

## 验证记录

离线定向回归与约 200 MB 有效 PDF 的采样记录分别保存于 `docs/testing/parser-pipeline-2026-11-05.md` 及相邻 JSON。已进行 Python 导入、PostgreSQL 方言的离线迁移 DDL 生成、Compose YAML 结构检查和 TypeScript 检查；未执行应用数据库迁移。

当前工作区已有多项其他未提交变更，本轮保留未提交状态，没有把其他工作纳入提交或修改既有历史。

## 独立发布维护流程

以下仅为待执行操作，本轮没有切换普通应用数据或启动新部署。

1. 暂停上传、停止全部旧论文消费者，排空原生进程及已执行任务；保存数据库、共享上传卷及消息队列证据。Agent 其他后台任务保持原有边界。
2. 在隔离环境通过真实验收后，维护期间执行数据库迁移至 `0022_parser_pipeline`。所有 API/Worker 必须共享同一上传卷、PostgreSQL 和 Redis。
3. 执行 `python -m app.maintenance.parser_pipeline` 查看清单；停止所有论文消费者后执行 `python -m app.maintenance.parser_pipeline --import-stopped-workers`，先跨任务导入远端占用，再按全局额度接纳和重建正确路由。延期任务保留，不能丢弃已知任务或清空未知证据。此命令不创建远端任务、不重解析已完成论文。
4. RabbitMQ 已存在的论文队列不能直接增加 immutable 队列参数。备份、确认无未确认消息且排空后，由维护人员重建相应空论文队列（32 条、1 MiB、reject-publish）；不得自动删除含消息的旧队列。Redis 只在成功 ACK 后删除论文消息，不用 MAXLEN 丢弃待处理消息。
5. 启动单个独立 paper Worker，核验全局配额、Outbox 和进度，再恢复上传。`PAPER_QUEUE_TRANSPORT` 继续选择现有 Redis 或 RabbitMQ，不自动切换。
6. 回滚先停新论文消费者并暂停上传，保留新批次记录和未知占用，再恢复经核对的旧版本；禁止新旧解析器同时消费。既有已完成论文、业务历史、会话及工作区不清理。

真实 PostgreSQL 锁/故障事务、Redis/RabbitMQ、MinerU、Qdrant 与完整入库仍需独立验收。本机无可用服务及容器工具，未用离线替身替代此结论。两篇真实大文件合计峰值 RSS ≤6 GiB、真实供应商吞吐与解析质量尚未验收。
