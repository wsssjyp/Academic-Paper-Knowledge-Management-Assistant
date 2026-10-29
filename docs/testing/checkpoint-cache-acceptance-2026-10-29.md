# Checkpoint Cache Aside 隔离定向验收（2026-10-29）

## 结论与边界

本轮 **40 项离线/既有定向回归 + 9 项真实 PostgreSQL/Redis 检查通过**。
证明版本失效、故障回源、原生 Runtime 连续对话/历史读取和图中断恢复路径可用；
不代表高并发、真实模型/MCP/沙箱或全容器应用发布验收完成。

缓存保持默认关闭。未在原应用数据库执行安装命令、迁移、数据清理或历史切换。
未修改 AGENTS.md，阶段 18–26 的状态与验收结论保持不变。

## 环境和执行

- Windows Python 3.11，本机已安装依赖；WSL 可用但没有项目依赖，本轮未另装依赖。
- LangGraph 1.2.15，langgraph-checkpoint-postgres 3.0.5，psycopg 3.3.3，redis-py 8.1.0。
- 专用 Compose：`deploy/compose.checkpoint-cache-acceptance.yml`。
- PostgreSQL 16.15，Redis 7.4.11，仅监听本机 25432/26379；未启动应用 Compose。
- 每项真实测试使用随机 `checkpoint_cache_test_<uuid>` schema 和专用 Redis 前缀。
  仅删除测试拥有的 schema/键，不使用 FLUSHDB；验收结束后关闭专用容器。

在仓库根目录启动隔离基础设施：

```powershell
docker compose -f deploy/compose.checkpoint-cache-acceptance.yml up -d --wait
```

在 `backend` 目录运行：

```powershell
$env:CONTEXT_MANAGEMENT_ENABLED='false'
python -m pytest tests/test_checkpoint_cache.py tests/test_phase20_history.py tests/test_phase20_runtime.py -q --tb=short

$env:CHECKPOINT_CACHE_TEST_POSTGRES_URL='postgresql://checkpoint_cache_test:checkpoint_cache_test@127.0.0.1:25432/checkpoint_cache_test'
$env:CHECKPOINT_CACHE_TEST_REDIS_URL='redis://127.0.0.1:26379/0'
python -m pytest tests/test_checkpoint_cache_postgres.py -q -s --tb=short
```

旧的 phase20 离线用例按上下文管理关闭的条件设计；本机 `.env` 已开启该能力，
第一次直接运行因此尝试访问未启动的应用数据库。最终回归仅通过测试进程环境变量
显式关闭，不修改 `.env`，也不把首次失败登记为通过。

最终结果：

- 离线及原有回归：`40 passed in 19.05s`。
- 真实检查：`9 passed, 1 warning in 30.87s`。
- warning 为 pytest-asyncio 的 `event_loop_policy` fixture 弃用提示；Windows
  psycopg 使用 SelectorEventLoop，未影响结果。

## 检查内容

离线验证覆盖最新/指定快照、消息类型和父配置往返、独立可变对象、pending writes、
已缓存数据删除重建、命名空间/数据库身份隔离、旧值晚回填、读期间版本变化、连续
变化有界退出、Redis 超时/断连、PostgreSQL 失败时拒绝旧缓存、取消传播、损坏/错误
身份/版本/pickle/超大载荷跳过，以及资源关闭。

真实检查覆盖：

1. 两个独立 Saver 实例共享缓存，原生未包装写入仍触发失效；pending writes、
   指定旧快照、删除与重建保持原生读取语义。
2. 在 Redis 回填前由另一个实例提交新快照，后续读取不被旧值污染。
3. 数据库事务回滚时版本也回滚；TRUNCATE 后缓存不可继续命中。
4. 子任务命名空间隔离；重新安装旋转 epoch，已有版本读取对象能观察到变化。
5. 真实 Redis 连接失败时读写仍经过 PostgreSQL；不停止其他 Redis 服务。
6. 原生 AgentRuntime 两轮执行，由独立实例恢复；历史分页继续固定原快照。
7. 图等待审批后由另一实例恢复，先前完成的工具节点没有重复执行。
8. 缺少触发器时 readiness 拒绝启用；独立安装 CLI 在测试 schema 内修复并通过校验。
9. 两种体积的快照各预热读取 100 次，验证完整快照回源次数不再增加，并测量写入成本。

## 测量结果与限制

以下是同一次最终测试的结果，单位为毫秒。文本字段为 ASCII，单条消息长度分别
为 1,000 和 64,000 字节；实际 Checkpoint 还包含消息和运行元数据。

| 文本字节数 | 缓存读取 p50 / p95 | 原生读取 p50 / p95 | 预热后读取数 | 完整快照回源数 |
|---|---|---|---|---|
| 1,000 | 4.47 / 5.14 | 2.80 / 3.49 | 100 | 0 |
| 64,000 | 5.51 / 6.88 | 3.81 / 5.39 | 100 | 0 |

完整回源次数由适配层调用原生 `aget_tuple` 的计数验证，并非服务器全局 SQL tracing。
版本查询仍然存在；缓存路径还有 Redis 往返、校验及反序列化。本机这两种快照
**没有显示延迟收益**，不能以命中率代替端到端性能结论。

对独立 schema 内的原生写入各采样 30 次：

| 模式 | 写入 p50 | 写入 p95 |
|---|---|---|
| 不安装触发器 | 5.85 | 6.75 |
| 安装版本触发器 | 6.16 | 6.89 |

样本较小且存在调度波动，只作环境记录，不作为通用开销比例承诺。多实例验证采用
受控交错，不是负载压测；后续需要按真实网络、快照体积及并发数评估再决定启用。

安装与回滚操作见 `docs/changes/2026-10-29-checkpoint-cache.md`。
