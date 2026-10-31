# 阶段 9 完成总结 — 实验建议工作台与上下文记忆

**完成日期**：2026-09-13

**Planner**：`docs/plans/phase-9.md`

## 阶段概述

本阶段将原有单次实验建议表单升级为完整的三栏实验建议工作台，并引入 SQLite 持久化的 thread、message、rolling summary、全局研究画像和待确认建议。生成追问时先加载最近 6 轮消息、thread summary 和两级研究画像，再执行 Query Rewrite，随后复用 Phase 8 的 Qdrant 混合检索、Neo4j 图谱上下文和纯向量降级。

主生成 Prompt 只允许注入历史消息的 role/content/status 等对话信息，上一轮 sources 与 report 会从主生成上下文中剥离，只能影响 Query Rewrite。报告中的 `related_papers` 在后端按本轮来源做代码级校验，无有效来源的实验会被删除。失败 user message 保留为 failed 状态，可在原 thread 内原地重试，唯一 assistant 约束保证顺序重试和唯一索引冲突都不会产生重复回复。

前端增加“论文库 / 实验建议 / 我的研究”三个工作区。实验建议工作台在桌面端采用 thread 列表、消息区、来源与实验详情三栏布局，移动端纵向堆叠；来源可跳回论文库选中论文。“我的研究”支持手动画像编辑、重置，以及自动建议的应用与忽略。

## 实际实现的文件清单

| 文件 | 说明 | 与规划差异 |
|---|---|---|
| `backend/app/config.py` | 增加 SQLite、记忆轮数、摘要间隔和上下文预算配置 | 无 |
| `backend/app/models/conversation.py` | 新增 thread、message、请求和 turn 响应模型 | 新增 reply_to_message_id 字段 |
| `backend/app/models/profile.py` | 新增全局画像、局部画像 patch 和画像建议模型 | 无 |
| `backend/app/services/conversation_store.py` | 新增 SQLite schema、CRUD、级联删除和建议应用 | 新增 assistant 唯一回复索引 |
| `backend/app/services/memory_service.py` | 实现三层记忆、rolling summary、thread 画像和显式建议提取 | 建议提取采用确定性标签解析，不增加每轮 LLM 调用 |
| `backend/app/services/query_rewriter.py` | 实现 Query Rewrite 与失败回退 | 无 |
| `backend/app/services/recommendation_context.py` | 共享来源检索、图谱降级、tags 和 16000 字符预算 | 计划未单列，为旧/新接口复用所需 |
| `backend/app/services/recommendation_workflow.py` | 实现完整 turn、失败状态、重试和并发唯一冲突兜底 | 计划未单列 |
| `backend/app/services/recommendation_agent.py` | 注入净化后的记忆并校验 related_papers | 无 |
| `backend/app/prompts/recommendation.py` | 增加 Query Rewrite、memory 和 summary prompt | 无 |
| `backend/app/services/vector_store.py` | Qdrant payload/RRF 保留结构化 tags | 计划未单列，为纯向量来源上下文所需 |
| `backend/app/routers/recommendation_threads.py` | 新增 thread、profile 和 message API | 无 |
| `backend/app/routers/research_profile.py` | 新增全局画像和建议 API | 无 |
| `backend/app/routers/recommendations.py` | 旧接口复用共享检索上下文 | 无 |
| `backend/app/main.py` | 初始化 SQLite 并注册新旧 router | 无 |
| `backend/tests/test_conversation_store.py` | SQLite CRUD、级联、重开持久化和建议测试 | 无 |
| `backend/tests/test_memory_service.py` | 最近轮次、exclude、摘要、隔离和画像测试 | 无 |
| `backend/tests/test_query_rewriter.py` | Rewrite 成功与失败回退测试 | 无 |
| `backend/tests/test_recommendation_threads_api.py` | thread、消息、失败重试、来源校验和并发冲突测试 | 无 |
| `backend/tests/test_research_profile_api.py` | 全局画像和建议 API 测试 | 无 |
| `backend/tests/test_recommendation_agent.py` | 记忆净化和 related_papers 校验测试 | 无 |
| `backend/tests/test_recommendation_api.py` | 旧推荐接口兼容测试 | 无 |
| `backend/tests/test_vector_store.py` | Qdrant tags 保留测试 | 无 |
| `frontend/src/types.ts` | 同步 thread/message/profile/suggestion 和 turn 类型 | 无 |
| `frontend/src/services/api.ts` | 增加 thread、message、profile 和 suggestion 客户端 | 增加 204/空响应处理 |
| `frontend/src/App.tsx` | 增加三个顶层工作区和来源跳转 | 无 |
| `frontend/src/components/MainNav.tsx` | 新增顶层导航 | 无 |
| `frontend/src/components/TopBar.tsx` | 接入导航和页面状态 | 无 |
| `frontend/src/components/RecommendationWorkspace.tsx` | 新增三栏工作台和 turn 编排 | 无 |
| `frontend/src/components/ThreadList.tsx` | thread 创建、选择、重命名和删除 | 无 |
| `frontend/src/components/MessageList.tsx` | 消息、生成状态、输入和重试 | 无 |
| `frontend/src/components/RecommendationContextPanel.tsx` | 来源、图谱状态和实验方案详情 | 无 |
| `frontend/src/components/ResearchProfilePage.tsx` | 我的研究页面 | 无 |
| `frontend/src/components/ProfileSuggestionPanel.tsx` | 待确认建议 apply/ignore | 无 |
| `frontend/e2e/app.spec.ts` | 导航、thread、追问、重试、来源跳转和画像 E2E | 无 |
| `docs/plans/phase-9.md` / `AGENTS.md` / `README.md` | 阶段状态、架构与使用说明 | 无 |

## 偏离规划的地方

- messages 表新增 `reply_to_message_id` 和部分唯一索引，用于保证一个 user message 最多只有一个 assistant reply。
- 新增 `recommendation_context.py` 和 `recommendation_workflow.py`，集中复用来源组装、失败状态和重试流程，避免旧/新接口逻辑分叉。
- Qdrant point 扩展保存结构化 tags；旧 point 不会自动回填，需要重新上传或后续补迁移。
- 自动画像建议采用用户消息中的显式标签解析，不额外调用 LLM，从而保持每轮约 2 次主 LLM 调用的预算。
- Playwright 断言通过后在当前 Windows/Edge 环境仍存在进程清理阻塞，需要人工终止。

## 遗留问题

| 级别 | 描述 | 责任角色 |
|---|---|---|
| P2 | 升级前已写入的 Qdrant point 没有 tags 回填路径；Neo4j 不可用时这些旧论文无法提供完整结构化来源上下文 | Backend |
| P2 | 并发 retry 通过唯一索引兜底，但当前测试模拟唯一冲突，没有执行真实双请求竞争测试 | Backend |
| P2 | Playwright 在当前 Windows/Edge 环境断言完成后不自动退出，需要在 CI 或清理进程后复验默认命令 | Frontend |
| P3 | E2E 的来源 mock 形态与实际 `retrieval_context.tags` 结构仍有差异，建议后续补真实契约快照 | Frontend |

## 下一阶段就绪状态

thread、message、rolling summary、研究画像和 Query Rewrite 已形成稳定 API，可继续实现研究画像自动学习、更多来源筛选或历史消息向量检索。开始前建议先补真实 Neo4j + Qdrant 降级集成测试。

## 验证结果

- 后端完整测试：`86 passed, 2 skipped, 5 warnings`
  - `python -m pytest tests -q -p no:langsmith -p no:cacheprovider --disable-warnings`
- 后端 Phase 9 定向测试：`37 passed, 5 warnings`
- 前端构建：`npm run build` 通过
- 前端 E2E：`npx playwright test --workers=1 --reporter=list` 8/8 用例 `ok`；断言完成后 Playwright 进程仍需人工终止
- 覆盖验证：thread/message 持久化、重开数据库、历史隔离、摘要间隔、Query Rewrite 回退、无来源/生成失败重试、唯一 assistant、Prompt 证据剥离、画像手动字段保护、纯向量降级、前端导航/会话/重试/画像交互
