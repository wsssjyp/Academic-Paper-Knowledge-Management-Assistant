# 上下文管理离线回归与后续验收

日期：2026-10-29。当前仅实现及离线回归，新能力默认关闭。

## 离线验证

在 `backend` 中执行：

```powershell
python -m pytest tests/test_context_api.py tests/test_context_engine.py tests/test_context_history.py tests/test_context_runtime.py tests/test_phase20_runtime.py tests/test_phase20_history.py tests/test_phase20_queue.py tests/test_phase21_graph.py tests/test_phase21_lifecycle.py tests/test_phase21_api.py tests/test_phase21_architecture.py tests/test_phase22_runtime.py tests/test_phase25_runtime.py tests/test_phase25_reviews.py tests/test_phase26_runtime.py tests/test_thread_deletion.py tests/test_agent_runtime.py tests/test_phase17_runtime.py -q
python -m alembic upgrade 0017_structured_memory:0018_context_history --sql
python -m alembic downgrade 0018_context_history:0017_structured_memory --sql
python scripts/context_acceptance.py --base-url http://isolated.invalid --thread-id isolated-only
```

在 `web` 中执行：

```powershell
npx tsc --noEmit
npx playwright test --config=playwright.context.config.ts
```

结果：**518 项后端相关回归通过**（35.50 秒），其中上下文引擎 94 项、历史服务 68 项、Runtime 集成 12 项、API/SQL 入队 8 项。TypeScript、9 项 Playwright（48.6 秒）、迁移 SQL 与 plan-only 验收脚本均已通过。

只读 Review 共两轮。第一轮发现并修复子任务自身待审上下文误拦截、模型节点恢复缺少最新治理栅栏、辅助模型逐调用预算缺口；第二轮未发现新的 P0/P1。后续定向自查还补上生命周期异步清理、精确工具参数回读、晚到 Checkpoint 覆盖与实际工具正文去重回归；当前无已知未解决的离线阻断项。

最终补充旧 Checkpoint 中临时子任务审核 SystemMessage 的输入投影治理：历史审核提示不继续注入，当前审核提示只保留控制指令，避免其内嵌旧结果绕过遗忘来源校验。原始 Checkpoint 不删除；相关 Runtime/专业协作 49 项定向回归通过。

离线 SQL 测试显式使用 SQLite 替身；模型、embedding 与 Qdrant 使用受控实现。它们不证明 PostgreSQL 锁、真实模型摘要质量、真实语义召回或供应商费用。

阻断回归覆盖：越权、损坏/过期引用、错误覆盖登记、遗忘来源及回声复活、子任务审核伪造、写操作重放、摘要提交后的治理变化、工具调用组和当前输入被静默裁剪。

## 后续真实环境操作说明（本轮未执行）

1. 仅使用独立 PostgreSQL 16 数据库、Qdrant collection、用户和会话，保留原应用数据。先核实迁移基线与备份，再显式升级 0018；角色需具备 `pg_trgm` trusted extension 权限。该迁移只建投影表/索引并允许维护 Run 的用户消息标识为 NULL，不回填历史。
2. 在隔离部署中设置 `CONTEXT_MANAGEMENT_ENABLED=true`，明确实际模型窗口和输出预留；只有验证匹配后才配置 tokenizer。普通部署保持默认关闭。
3. 用 `python scripts/context_history_backfill.py --user-id USER --thread-id THREAD` 只读查看明确选中的回填计划；需要写入时显式添加 `--apply`，需要 embedding/Qdrant 写入时再添加 `--index-vectors`。持久游标支持续跑，不调用 Checkpoint setup，不切换应用。
4. 使用隔离会话稳定引用进行 HTTP 验收：

```powershell
python scripts/context_acceptance.py --base-url http://ISOLATED_HOST --thread-id ISOLATED_THREAD --reference STABLE_REFERENCE --forbidden-thread OTHER_USER_THREAD --compact --execute --report context-acceptance.json
```

令牌通过 `CONTEXT_ACCEPTANCE_TOKEN` 环境变量提供，脚本不输出令牌或对话正文。去掉 `--execute` 时只显示计划；`--compact` 明确入队维护 Run。该探针只覆盖 API 状态/原文校验、权限、幂等和可恢复运行，不能替代后续模型/MCP/Qdrant 验收。

5. 真实模型校准：长中文与英文技术历史、精确数字/更正、3 批摘要边界、48,000 触发与 32,000 目标、4 轮间隔、20% 门槛、支线追问/任务切换、供应商流式 usage 和缓存字段缺失。比较来源覆盖、摘要语义质量与主任务约束，不能只比较 token 数。
6. 真实协议/恢复：在摘要提交前后、工具执行后和暂停处停止进程；重新启动后同 Run 恢复，完成写操作次数必须仍为一。并发请求、同用户队列、错误 interrupt/checkpoint、失效会话和跨用户读取必须拒绝。
7. 索引故障：关闭语义服务后仍可关键词检索并报告降级；滞后/撤销/遗忘/会话删除应在权威查询中即时生效。确认异步重试/清理，再验证两个独立用户间正文去重范围与下载权限。
8. 完成证据后另行决定应用迁移和启用；阶段 18–26 的原状态与结论不因本轮离线通过而变化。
