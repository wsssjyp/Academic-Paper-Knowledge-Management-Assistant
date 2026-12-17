# 统一评测：离线回归

开始：2026-10-31T22:48:09.540614+08:00

本次独立组合：394 passed、0 failed、0 errors、3 skipped；总计 397；墙钟 45.359 秒。
命令退出码：0；超时：False。

| 模块 | 总数 | 通过 | 失败 | 错误 | 跳过 | 用例累计秒 |
|---|---:|---:|---:|---:|---:|---:|
| tests.test_agent_runtime | 2 | 2 | 0 | 0 | 0 | 0.109 |
| tests.test_context_api | 8 | 8 | 0 | 0 | 0 | 0.452 |
| tests.test_context_engine | 94 | 94 | 0 | 0 | 0 | 0.449 |
| tests.test_context_history | 68 | 68 | 0 | 0 | 0 | 6.598 |
| tests.test_context_runtime | 12 | 12 | 0 | 0 | 0 | 0.653 |
| tests.test_intent_evaluation | 7 | 7 | 0 | 0 | 0 | 0.074 |
| tests.test_intent_prediction | 2 | 2 | 0 | 0 | 0 | 0.046 |
| tests.test_intent_router | 21 | 21 | 0 | 0 | 0 | 1.332 |
| tests.test_phase24_files | 6 | 6 | 0 | 0 | 0 | 0.211 |
| tests.test_phase24_sandbox | 19 | 19 | 0 | 0 | 0 | 1.148 |
| tests.test_phase24_shared | 6 | 5 | 0 | 0 | 1 | 0.24 |
| tests.test_phase24_subtasks | 19 | 19 | 0 | 0 | 0 | 0.631 |
| tests.test_phase25_runtime | 26 | 26 | 0 | 0 | 0 | 1.267 |
| tests.test_phase26_index | 17 | 15 | 0 | 0 | 2 | 0.113 |
| tests.test_phase26_lifecycle | 45 | 45 | 0 | 0 | 0 | 3.88 |
| tests.test_phase26_recall | 30 | 30 | 0 | 0 | 0 | 0.119 |
| tests.test_phase26_runtime | 15 | 15 | 0 | 0 | 0 | 0.665 |

## 失败与跳过

- `tests.test_phase26_index::test_real_qdrant_memory_filter_and_delete_contract` — skipped：Real Qdrant acceptance is explicitly deferred
- `tests.test_phase26_index::test_real_postgres_migration_atomic_correction_forget_and_qdrant_isolation` — skipped：Real PostgreSQL/Qdrant acceptance is explicitly deferred
- `tests.test_phase24_shared::test_symlinks_are_rejected` — skipped：Host does not permit creation of symlinks

## 证据边界

使用当前工作区源代码，未修复或改写业务代码。测试子进程显式关闭上下文/Router/沙箱等全局连接入口，单项夹具按需启用并注入受控实现。真实服务开关 PHASE26_RUN_REAL_TESTS=0。

SQLite、内存 Checkpoint、受控模型、Qdrant-local 和假 SDK 仅验证确定性功能行为；不证明真实模型质量、数据库分布式锁、真实沙箱生命周期、线上性能或供应商费用。

同一模块参数化用例按 pytest 收集计数；当前批次与历史报告的重叠测试不重复累计。

## 工作区一致性

测试前后相关源码哈希变化：无

完整命令、非敏感环境覆盖和 SHA-256 清单见 offline-manifest.json；原始输出见 offline-pytest.log；机器可读用例结果见 offline-junit.xml。
