# Phase 26 离线实施验证

日期：2026-10-29。实现及离线回归已交付，真实环境及数据切换验收未执行。阶段保持进行中。

## 验证环境与边界

- 后端使用当前 Python 3.11 和项目已安装依赖。生命周期测试显式注入 SQLite SQL session 替身，禁用 PostgreSQL advisory lock；不能以此证明 PostgreSQL 锁、JSONB、并发事务和迁移执行的真实保证。
- 向量测试使用实际异步 Qdrant-local 客户端和注入 Embedding；不能证明服务端 payload 索引性能、实际部署版本、真实向量质量或模型提取质量。
- 浏览器使用已安装 Edge、Next.js 开发服务及模拟 API；未调用原应用的业务修改接口。检查 1440、768、390 宽度截图。
- 保留原会话、工作区、数据和配置。未进行真实迁移、批量导入、collection 初始化、项目模式切换、普通应用部署或 A/B 实验。

## 后端

在 backend 目录执行最终组合：

```powershell
python -m pytest tests/test_phase26_lifecycle.py tests/test_phase26_recall.py tests/test_phase26_index.py tests/test_phase26_runtime.py tests/test_phase20_memory.py tests/test_phase20_runtime.py tests/test_phase25_runtime.py tests/test_draft_memory.py tests/test_phase24_subtasks.py tests/test_phase25_reviews.py tests/test_profile_scopes.py tests/test_phase21_graph.py tests/test_phase22_runtime.py tests/test_mcp_boundaries.py tests/test_governance.py tests/test_phase23_progress.py -q
```

结果：**284 passed、2 skipped**。两项跳过的是明确留后的真实 Qdrant 和 PostgreSQL/Qdrant 验收。两个 warning 分别来自既有向量客户端 HTTP 配置和 Qdrant-local 不支持实际 payload 索引的提示；未据此声称真实服务已验收。

组合包含虚拟记忆写结果缓存的补充参数化用例；`tests/test_phase26_runtime.py -q` 为 **15 passed**，与阶段 20、25 Runtime 合并复核为 **50 passed**，不与组合中的同名测试重复累计。SQLite 替身依赖 aiosqlite 已加入 dev 依赖，不改变生产 PostgreSQL 持久化要求。

关键覆盖：

- 新条目来源、不可变修订、精确重复来源合并、同 Run 不同引用片段的独立证据与原文位置。
- 明确更正、固定冲突、多个候选目标、来源整体存在替代选项/条件/疑问，以及提取器截掉“尚未决定”尾部的情况。
- 迟到来源不能复活旧值，包括提取器漏掉事实键；遗忘及重复源抑制立即生效，索引删除尚未成功也不进入上下文。
- 提取发生在事务外；最终提交检查租约、身份、作用域和项目模式。旧 Worker 丢失 token 不发布条目，任务和条目提交同一事务。
- 前台不执行后台提取；未同步原文受预算约束，遗忘源不再补入。被抑制来源正常结束，不无意义反复重试。
- 召回由数据库回查，旧版本、跨用户/项目、错误全局类型、待确认、过期及遗忘条目不能变成模型事实。
- 每次模型调用及恢复时重新验证引用；历史 `memory_read/search/suggest` 和虚拟记忆 `file_read/search/write` 内容清退，包括精确 `/memories` 和 `/memories/` 根路径。Checkpoint 原文保留，不修改历史来源。
- 影子模式不改变原模型输入；子任务只接收分配的引用、不搜索任意项目记忆、不写长期记忆。
- 画像替代 ID/版本 CAS、固定画像修改确认、分页/全局偏好、同步任务诊断和版本化幂等重试。
- 历史导入可预览、续跑和幂等，被遗忘来源跳过不阻塞后续独立来源；维护仅显式过期和生成待确认整理建议。

Python 编译检查通过；`python -m alembic heads` 返回唯一 head `0017_structured_memory`。冻结迁移的离线 SQL 生成通过：

```powershell
python -m alembic upgrade 0016_tool_execution_claim:0017_structured_memory --sql
```

仅包含 8 张新表、对应索引/外键及 Alembic 版本更新。没有实际执行迁移。

## 前端

在 web 目录：

```powershell
npx tsc --noEmit --incremental false
npx playwright test e2e/phase26-memory.spec.ts e2e/chapter-memory.spec.ts --workers=1
npx playwright test --config=playwright.phase26.config.ts e2e/live-review-fixes.spec.ts --grep profile --workers=1
```

结果：TypeScript 通过；新阶段 12 项、既有章节/自由笔记 3 项及既有画像 4 项，共 **19 项不同浏览器用例通过**。覆盖全局偏好创建后仍可管理/遗忘、来源对象定位、待确认与有效分离、409 保留编辑、刷新/项目响应竞态、显式恢复、画像基础条目及版本、建议的待确认响应、失败提取的诊断重试，以及三种宽度布局。

运行旧画像测试的默认配置第一次因本机未安装 Playwright Chromium 而无法启动浏览器，没有将其算成功；新增独立阶段配置复用已安装 Edge 后 4 项通过。首轮旧 Runtime 存在局部导入导致的 SystemMessage 绑定错误、旧记忆工具清单断言过时，均已修正并通过上述组合回归。

视觉记录在 `.taste-skill/phase26/`。局部面板检查零 FAIL，独立快照有一项保留 420px 辅助栏周边留白提示；完整旧工作台另有既存问题，详见该目录 notes.md，未声称全应用视觉检查无问题。

## 有界独立审查

按项目规范执行两轮定向审查和修复，不进行无限循环。

1. 前后端契约审查发现全局偏好列表遗漏、来源 locator 对象显示错误、画像建议的 pending_confirmation 被当作失败、全局索引队列未计入项目诊断。均已修复，补充浏览器/SQL 替身回归。
2. 后端边界审查验证了来源和租约路径，并复现歧义更正可自动选取单个方案的问题；已增加权威完整原文的保守歧义守卫。结合迟到无事实键源防复活、历史工具缓存清退进行第二轮定向复核；发现精确 `/memories` 根路径遗漏，随后统一路径判断并增加根路径及写结果回归。最终这些确定性复现用例均通过。

在本轮已审查并测试的范围内没有保留已确认的 P0/P1。该结论不等于全仓穷尽审计或真实 PostgreSQL/外部服务验收。Codebase Memory MCP 工具本轮不可用，使用定向源码核验，图谱 generation/覆盖未核实。

## 效果评估与待验收

固定语料 80 个标注多轮案例，开发 60、保留 20。执行：

```powershell
python scripts/memory26.py evaluate --split holdout --output ../docs/testing/phase26-memory-replay-holdout.json
```

结果存为 `phase26-memory-replay-holdout.json`。这是固定候选回放与旧笔记前缀近似方案的配对比较。Recall@K、当前事实选择及误用率只证明该回放中的规则行为；延迟仅为 Python 选择耗时。没有写入预测时无依据写入率为 null。不能据此宣称真实 Embedding、模型生成或线上效果改善。

真实集成入口需显式 `PHASE26_RUN_REAL_TESTS=1`，并提供独立、名称受保护的 `PHASE26_POSTGRES_TEST_URL` 和 `PHASE26_QDRANT_TEST_URL`；使用随机隔离 schema/collection，禁止指向原应用数据。本轮未设置这些开关或执行真实集成。

后续仍需真实 PostgreSQL 16 事务/并发/恢复、Qdrant 服务端隔离与删除失败、实际 Embedding/模型提取效果、后台负载与两秒向量期限、历史来源人工确认、应用迁移和逐项目发布。阶段 18–25 的历史验收结论未修改。
