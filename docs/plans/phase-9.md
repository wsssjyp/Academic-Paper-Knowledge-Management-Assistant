# 阶段 9 规划 — 实验建议工作台与上下文记忆

**日期**：2026-09-13
**Planner**：Codex（主 agent）
**状态**：已完成（2026-09-13）

## 前置条件

- 阶段 8 已完成，推荐接口支持 Neo4j 图谱和纯向量降级。
- 现有 Qdrant 混合检索、Neo4j 图谱和论文上传流程保持可用。
- 项目当前没有登录体系和用户表，第一版按单用户本地应用实现。
- 第一版不引入缓存中间层，但保留未来插入缓存的位置。

## 本阶段目标

将现有单次实验建议表单升级为完整的实验建议工作台，并引入可持久化的会话记忆、全局研究画像和查询改写。

## 页面结构

顶层导航增加三个工作区：

```text
论文库
实验建议
我的研究
```

桌面端实验建议页面采用三栏布局：

```text
左栏：thread 会话列表
中栏：聊天内容、生成阶段和重试状态
右栏：来源论文、图谱上下文、实验方案详情
```

移动端改为纵向堆叠。来源论文默认在右栏展开，点击“在论文库打开”后切换到论文库工作区并选中对应论文。无 Neo4j 节点时显示“暂无图谱数据”。

## SQLite 数据模型

新增本地 SQLite 文件：

```text
backend/data/recommendations.db
```

`backend/data/` 已在 `.gitignore` 中忽略。

### research_profile

第一版使用单用户默认行，保留未来多用户扩展字段：

```text
id
user_id
research_directions_json
resources_json
data_constraints_json
method_preferences_json
fixed_papers_json
custom_fields_json
field_sources_json
updated_at
```

默认记录：

```text
id = "default"
user_id = null
```

### threads

```text
id
title
summary
summary_updated_at
thread_profile_json
created_at
updated_at
```

### messages

```text
id
thread_id
role
content
status
report_json
sources_json
memory_json
rewritten_query
error
created_at
```

`status` 支持：

```text
pending
completed
failed
```

### profile_suggestions

```text
id
field_key
value_json
source_thread_id
source_message_id
status
created_at
```

`status` 支持：

```text
pending
applied
ignored
```

## 记忆策略

采用三级记忆：

```text
最近 6 轮消息原文
+ thread rolling summary
+ 全局研究画像和 thread 局部画像
```

生成建议时注入：

```text
当前问题
+ 最近 6 轮对话
+ thread.summary
+ 全局研究画像
+ thread 局部画像
+ 本轮混合检索来源
```

上一轮来源论文不自动成为本轮证据，只影响 Query Rewrite。用户固定论文或明确要求复用上一轮论文时才加入上下文。

全局研究画像区分手动字段和自动字段：

```text
手动字段：用户填写，优先级最高，不被自动摘要覆盖
自动字段：从对话中提取，先进入待确认建议
冲突字段：保留两个值并标记来源
```

thread 局部画像自动更新，只影响当前会话。

每 4 轮对话更新一次 rolling summary。摘要更新失败只记录日志，不让本轮主报告失败。

## Query Rewrite

每次检索前根据以下内容生成一个可独立检索的 query：

```text
当前用户问题
+ 最近 6 轮对话
+ thread.summary
+ 全局研究画像
+ thread 局部画像
```

改写失败时使用用户原始问题，不阻断检索。

## 生成流程

```text
1. 保存 user message，status = pending。
2. 加载最近 6 轮、rolling summary、全局和 thread 局部画像。
3. 执行 Query Rewrite。
4. 执行 Qdrant dense + BM25 混合检索。
5. 查询 Neo4j 图谱上下文；缺失时使用 Qdrant 文本上下文。
6. 组装上下文预算。
7. 调用 LLM 生成简短回复和结构化报告。
8. 校验 related_papers，只保留本轮来源中的论文 ID。
9. 保存 assistant message，更新 user message 为 completed。
10. 更新 thread 标题和摘要。
11. 提取需要用户确认的全局画像建议。
```

每轮约 2 次 LLM 调用：

```text
Query Rewrite
主报告生成
```

每 4 轮额外 1 次摘要调用。第一版不做历史消息向量检索。

## 上下文预算

新实验建议页：

```text
top_k 默认 5，最大 10
```

单篇来源最多注入：

```text
title
abstract，最多 1200 字符
directions
proposed_methods
compared_methods
datasets
最多 3 条 result_summaries
最多 2 条 innovations
graph_context_available
```

整轮总预算：

```text
最多 10 篇来源
总注入文本约 16000 字符
超预算时按融合排名从低到高裁剪
```

旧 `POST /api/recommendations` 保持最大 `top_k = 20`，避免破坏兼容性。

## API 契约

保留旧接口：

```text
POST /api/recommendations
```

新增 thread 接口：

```text
GET    /api/recommendation-threads
POST   /api/recommendation-threads
GET    /api/recommendation-threads/{thread_id}
PATCH  /api/recommendation-threads/{thread_id}
DELETE /api/recommendation-threads/{thread_id}
POST   /api/recommendation-threads/{thread_id}/messages
PATCH  /api/recommendation-threads/{thread_id}/profile
```

新增全局研究画像接口：

```text
GET    /api/research-profile
PATCH  /api/research-profile
POST   /api/research-profile/reset
GET    /api/research-profile/suggestions
POST   /api/research-profile/suggestions/{suggestion_id}/apply
POST   /api/research-profile/suggestions/{suggestion_id}/ignore
```

`POST /messages` 一次返回本轮用户消息、assistant 消息、报告、来源和更新后的记忆状态。

## 失败与重试

```text
无检索结果
  -> 提示未找到相关论文
  -> 允许修改问题后重试

Neo4j 不可用
  -> 自动使用纯向量模式

Query Rewrite 失败
  -> 使用原始问题

主生成失败
  -> user message 保留，status = failed
  -> 不创建空 assistant message
  -> 前端显示重试
  -> 重试复用原 user message

摘要更新失败
  -> 不影响主报告
```

## 后端任务

| 文件 | 任务 |
|---|---|
| `backend/app/config.py` | 增加 SQLite 路径、记忆轮数和摘要间隔配置 |
| `backend/app/models/conversation.py` | 新增 Thread、Message、来源和响应模型 |
| `backend/app/models/profile.py` | 新增全局画像、局部画像和待确认建议模型 |
| `backend/app/services/conversation_store.py` | 实现 SQLite schema、CRUD 和事务 |
| `backend/app/services/memory_service.py` | 实现三层记忆、摘要、画像合并和自动提取 |
| `backend/app/services/query_rewriter.py` | 实现 Query Rewrite 和失败降级 |
| `backend/app/services/recommendation_agent.py` | 支持 history、profile、rewritten query 和双层响应 |
| `backend/app/prompts/recommendation.py` | 更新主报告和记忆相关 prompt |
| `backend/app/routers/recommendation_threads.py` | 新增 thread 和 message API |
| `backend/app/routers/research_profile.py` | 新增全局画像和建议 API |
| `backend/app/routers/recommendations.py` | 保留旧接口并复用新的上下文组装逻辑 |
| `backend/app/main.py` | 初始化 SQLite 并注册新路由 |
| `backend/tests/test_conversation_store.py` | 覆盖 CRUD、隔离、删除和持久化 |
| `backend/tests/test_memory_service.py` | 覆盖摘要、画像合并和待确认建议 |
| `backend/tests/test_query_rewriter.py` | 覆盖改写和失败回退 |
| `backend/tests/test_recommendation_threads_api.py` | 覆盖 thread、message、重试和来源校验 |
| `backend/tests/test_research_profile_api.py` | 覆盖全局画像和字段重置 |

## 前端任务

| 文件 | 任务 |
|---|---|
| `frontend/src/App.tsx` | 增加论文库、实验建议、我的研究三个顶层工作区 |
| `frontend/src/services/api.ts` | 增加 thread、message、profile 和 suggestion 客户端 |
| `frontend/src/types.ts` | 同步 thread、message、画像和报告类型 |
| `frontend/src/components/MainNav.tsx` | 新增顶层导航 |
| `frontend/src/components/RecommendationWorkspace.tsx` | 新增三栏建议工作台 |
| `frontend/src/components/ThreadList.tsx` | 新增会话列表、重命名和删除 |
| `frontend/src/components/MessageList.tsx` | 新增消息、进度、失败和重试 |
| `frontend/src/components/RecommendationContextPanel.tsx` | 新增来源、图谱和实验详情 |
| `frontend/src/components/ResearchProfilePage.tsx` | 新增全局研究画像页面 |
| `frontend/src/components/ProfileSuggestionPanel.tsx` | 新增待确认建议 |
| `frontend/src/components/GraphPanel.tsx` | 支持从来源跳转和纯向量模式的“暂无图谱数据”状态 |
| `frontend/src/components/TopBar.tsx` | 接入顶层导航和页面标题 |
| `frontend/e2e/app.spec.ts` | 覆盖导航、会话、追问、重试和画像编辑 |

## 实现顺序

1. 设计 SQLite schema 和数据访问层。
2. 实现全局画像、thread 局部画像和待确认建议。
3. 实现 Query Rewrite 和三层记忆组装。
4. 扩展推荐 Agent 和 API。
5. 实现顶层导航和三栏实验建议工作台。
6. 实现 `我的研究` 页面和来源跳转。
7. 补齐后端、前端和 E2E 测试。
8. 完成阶段总结并更新 AGENTS 阶段记录。

## 兼容策略

- 旧 `POST /api/recommendations` 保持可用。
- 旧 `RecommendationPanel` 被新工作台替换，但保留旧 API 类型兼容。
- 首次启动自动创建 SQLite 表，不要求手动执行迁移。
- 删除 thread 不影响论文、Qdrant、Neo4j 和全局研究画像。
- 受影响的旧接口只在测试中调整断言，不删除对外能力。

## 验证标准

- thread 和 message 在后端重启后仍然存在。
- thread 之间历史记忆严格隔离。
- 全局研究画像跨 thread 生效。
- 自动提取的全局字段不会直接覆盖手动字段。
- 追问可以通过 Query Rewrite 正确检索。
- 无 Neo4j 图谱时仍能生成来源化的建议。
- 无有效来源的实验不会返回。
- 失败消息可以原地重试，不产生重复 assistant 消息。
- 前端构建和相关 Playwright 测试通过。
- 无未解决 P0/P1。

## 不涉及内容

- 不实现登录、权限和多用户隔离，仅预留 `user_id`。
- 不实现缓存中间层。
- 不实现逐字流式输出。
- 不实现历史消息向量检索。
- 不自动清空或重建 Neo4j。

## 阶段完成条件

1. 三栏实验建议工作台和 `我的研究` 页面可正常使用。
2. thread、message、全局画像和待确认建议完成持久化。
3. Query Rewrite、摘要更新、失败重试和来源绑定通过测试。
4. 旧接口保持兼容。
5. 完成 `docs/phases/phase-9.md` 阶段总结并更新 AGENTS 阶段记录。
