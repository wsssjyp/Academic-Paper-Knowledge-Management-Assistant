# 阶段 3 规划 — 知识图谱 + 向量存储

**日期**：2026-09-06
**Planner**：Codex（主 agent）
**状态**：规划完成，待派发 Backend 子 agent

## 前置条件

- ✅ 阶段 1：PDF 解析 + 上传 API（ParsedPaper 模型完整）
- ✅ 阶段 2：LLM 标签提取（TagSet 模型 + extract_tags 完整）
- ✅ Neo4j/ChromaDB 依赖已写入 pyproject.toml
- ✅ 图谱 schema 枚举（NodeLabel / RelationType）已定义
- ✅ GraphStore 类已实现：init_schema / create_paper / get_paper_subgraph / search_by_direction

## 本阶段目标

将论文标签写入 Neo4j 图谱，abstract 向量写入 ChromaDB，串联完整 pipeline，并暴露图谱查询 API。

## 剩余待实现文件

| 文件 | 说明 |
|---|---|
| backend/app/services/vector_store.py | ChromaDB 操作：init_collection / index_paper / semantic_search |
| backend/app/routers/graph.py | GET /api/graph/subgraph/{paper_id} 子图查询 API |
| backend/app/routers/papers.py（修改） | upload 端点扩展：解析 → 标签提取 → 图谱写入 → 向量写入 |
| backend/app/main.py（修改） | 注册 graph 路由，startup 中初始化 Neo4j schema + ChromaDB collection |

## API 契约

### POST /api/papers/upload（扩展）

原返回 `ParsedPaper`，扩展后返回含 tags 的完整 ParsedPaper：
- 步骤：parse_pdf → extract_tags → graph_store.create_paper → vector_store.index_paper
- paper.tags 字段被填充
- 去重逻辑保留（在解析后立即检查）

### GET /api/graph/subgraph/{paper_id}

返回格式：
```json
{
  "paper": { "paper_id": "...", "title": "...", ... },
  "edges": [
    { "type": "BELONGS_TO", "target": { "name": "NLP", ... } },
    { "type": "PROPOSES", "target": { "name": "Transformer", ... } }
  ]
}
```

### 启动初始化

在 main.py 的 startup 事件中：
- 调用 graph_store.init_schema() 创建 Neo4j 约束
- 调用 vector_store 初始化 ChromaDB collection

## 实现顺序

1. vector_store.py（独立模块，无上游依赖）
2. routers/graph.py（依赖 graph_store 已就绪）
3. 扩展 routers/papers.py 的 upload 端点（依赖 vector_store + tag_extractor + graph_store）
4. 更新 main.py（注册路由 + 启动初始化）

## 子 agent 分派

本次仅需 **Backend** 子 agent（无前端变更），通过 `multi_agent_v1.spawn_agent` 下发，使用 `fork_context=true` 继承主 agent 的阶段上下文。

子 agent 的硬性约束：
- **只修改 backend/ 目录下的代码文件**
- **禁止执行任何 git 命令**
- 完成后主 agent 负责 git add + git commit
- 主 agent 通过 `multi_agent_v1.wait_agent` 收集结果，必要时通过 `multi_agent_v1.send_input` 追加修复指令
