# Checkpoint Redis Cache Aside（2026-10-29）

## 实现与边界

新增 `CacheAsideCheckpointSaver`，由 `AgentResources` 在显式开启后统一包装原生
PostgreSQL Saver。主图、只读历史和专业子任务复用同一适配层，原有 API、
`agent-state-v1`、队列、执行锁、审批及正式正文接受边界不变。

本轮只实现 Checkpoint 读取缓存，不改历史分页或消息体积，不缓存 Store，
不清理历史，不执行应用数据库安装/迁移，不变更阶段 18–26 状态及验收结论。

## 一致性协议

- PostgreSQL 是唯一事实源。每次缓存读取先从主数据库查询小型版本记录；
  不把旧快照当作 PostgreSQL 不可用时的降级数据。
- 版本按实际数据库/schema、`thread_id`、`checkpoint_ns` 隔离，含随机代际和
  递增 revision。安装元数据还含 epoch，重新安装会旋转 epoch，运行中读取也会
  读取该 epoch。不同数据库端点和安装实例的键不会混用。
- 在 `checkpoints`、`checkpoint_blobs`、`checkpoint_writes` 上安装语句级
  INSERT/UPDATE/DELETE 触发器，通过 transition tables 归并受影响命名空间，
  在原写入事务内递增版本。TRUNCATE 使全部已登记命名空间失效。
- 旧命名空间首次读取仅创建一条版本基线。删除会话不删除版本记录；即使重建
  版本记录，新随机代际也避免复用旧键。无需扫描或回填历史消息。
- `aget_tuple` 支持最新及指定 checkpoint。缓存命中以请求期间读取的已提交版本
  为线性化点；命中后发生的并发提交不等于命中结果错误。既有执行锁继续负责
  审批与恢复时的串行约束，缓存不代替事务状态守卫。
- 未命中先读原生 Saver，再查版本。版本相同才回填；不同则重新读取一次。
  连续冲突时最后一次原生读取不回填，不无限重试。旧读取即便延迟回填，也只写入
  旧版本键，新读取不会使用它。pending writes 的变化也会使缓存失效。
- 写入、删除、复制、修剪和历史枚举委托原生 Saver；同步接口不使用缓存。
  新写入不主动填缓存。旧键通过 TTL 回收，不依赖 Redis DEL 的成功保证一致性。

载荷保留完整 CheckpointTuple，包括消息类型、父配置和 pending writes，复用
原生序列化器；不允许 pickle。校验格式、大小、校验和和会话/命名空间/快照身份。
缓存命中返回独立反序列化对象，不共享可变图状态。不存在的快照不缓存，超大或
不可序列化的快照直接回源。

## 安装、开启与回滚

所有命令从 `backend` 目录运行，连接取自该进程的 `POSTGRES_URL`，与原 Saver
保持完全相同的 DSN/search_path。安装命令解析实际可见的三个原生表所在 schema，
不会因为 `LANGGRAPH_SCHEMA` 配置存在就移动既有表。

1. 在目标环境显式运行 `python -m app.maintenance.checkpoint_cache install`。
   命令先执行原生 Saver.setup，再用一个事务安装版本表/函数/触发器；安装期间
   对原生表持有写互斥锁。需要相应 DDL 权限，应安排维护窗口。
2. 设置 `CHECKPOINT_CACHE_ENABLED=true` 后重启目标 API/Worker。启动只校验
   缓存结构，不自动安装。缺失或触发器未就绪时明确记录警告并使用原生 Saver。
3. 可通过 `CHECKPOINT_CACHE_REDIS_URL` 使用独立 Redis；留空则复用 `REDIS_URL`。
   不修改共享 Redis 的淘汰策略，不执行 FLUSHDB。队列 Streams 不受缓存安装影响。
4. 回滚时设置 `CHECKPOINT_CACHE_ENABLED=false` 并重启。版本表和触发器可保留，
   原生 Saver 仍可使用；这也意味着关闭读取缓存后仍有触发器的写入成本。

默认 TTL 为 300 秒，抖动 ±10%；Redis 单次操作超时 0.1 秒；单条序列化
载荷上限 4 MiB。完整配置示例见 `backend/.env.example`。Redis 客户端和版本连接
随应用生命周期复用及关闭，缓存可用性不成为 Redis 网络连通性的启动前置条件。

Redis 断连、超时、错误格式或损坏载荷按未命中处理；PostgreSQL 错误正常传播，
不降级为缓存或内存。任务取消正常传播。仅记录事件、耗时、计数和大小，不记录
对话正文、完整键或连接凭证。适配层 `metrics` 提供进程内计数及累计耗时，成功
事件使用 DEBUG 日志，Redis 故障警告按实例限频；不新增公开监控 API。

运维不得在启用期间停用/删除触发器。升级 Saver 表结构后应重新校验/安装并重启；
数据库备份恢复或复制到同一端点后，应在重新开放缓存读取前重新安装以旋转 epoch，
避免恢复旧版本标识时复用 Redis 内容。

## 验证与性能限制

离线测试覆盖晚回填、版本冲突、连续冲突的有界退出、命名空间隔离、故障回源、
取消、载荷校验及资源生命周期；真实验收使用独立 PostgreSQL 16 和 Redis、随机
schema 和专用前缀。运行方式和结果见
`docs/testing/checkpoint-cache-acceptance-2026-10-29.md`。

缓存命中仍需一次版本查询、Redis 网络往返及载荷反序列化。降低完整快照查询数
不等于降低端到端延迟；本机小/中等快照测量没有显示延迟收益，默认保持关闭，
后续是否开启应根据实际快照体积、数据库负载和网络拓扑压测决定。本次不声称
高并发或完整应用发布验收通过。
