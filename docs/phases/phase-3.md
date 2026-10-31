# 阶段 3 完成总结 — 知识图谱 + 向量存储

**完成日期**：2026-09-07

## 目标实现情况

本阶段完成了论文上传后的完整持久化管道：

1. `parse_pdf` 解析论文并生成 `ParsedPaper`。
2. `extract_tags` 生成 `TagSet`。
3. `GraphStore.create_paper` 将 `Paper / Direction / Method / Dataset /Innovation / Result` 写入 Neo4j，并创建阶段 3 规划中的全部关系。
4. `VectorStore.index_paper` 使用 OpenAI embedding 与 ChromaDB 持久化论文摘要向量。
5. `GET /api/graph/subgraph/{paper_id}` 返回论文 1-hop 子图。
6. FastAPI 启动时初始化 Neo4j schema 与 ChromaDB collection。

此外，本阶段补修了阶段 2 提交中的字符串转义问题，避免相关 Python 文件无法导入；`VectorStore.index_paper` 改用 `upsert`，使同一 `paper_id` 重复索引具备幂等性；标签合并逻辑会忽略异常的 LLM 返回项。

## 实际修改文件

| 文件 | 说明 |
|---|---|
| `backend/app/services/graph_store.py` | Neo4j 写入、子图查询、方向检索；修复字符串转义 |
| `backend/app/services/vector_store.py` | ChromaDB 初始化、embedding 索引、语义检索；改为幂等 upsert |
| `backend/app/services/tag_extractor.py` | 标签合并增强；修复字符串转义 |
| `backend/app/prompts/tag_extraction.py` | 修复提示词文件字符串转义 |
| `backend/app/routers/papers.py` | 上传接口串联标签提取、Neo4j、ChromaDB |
| `backend/app/routers/graph.py` | 暴露子图查询 API |
| `backend/app/main.py` | 注册图谱路由并在启动时初始化存储 |
| `backend/pyproject.toml` | 增加 `pytest-asyncio` 开发依赖 |
| `backend/.gitignore` | 忽略本地密钥、缓存、持久化和上传产物 |
| `backend/tests/*` | 标签合并、图谱写入、向量索引、上传管道和子图 API 测试 |

## 验证结果

已运行：

```text
python -m pytest tests -q -p no:langsmith -p no:cacheprovider --disable-warnings
```

结果：`17 passed, 0 failed, 0 errors`。覆盖内容：

- 标签提取 JSON prompt 与 LLM 异常输入处理。
- Neo4j 全 schema 关系写入。
- 子图查询与未知论文返回。
- 向量索引、空摘要跳过、重复索引 upsert、Top-K 检索。
- PDF 上传到标签、图谱、向量的完整 API 管道。
- 子图查询 API。

`python -m compileall` 曾因已有 `__pycache__` 文件权限受限失败；随后以测试导入覆盖了相应源码文件，测试执行成功。本机不加 `-p no:cacheprovider` 时，pytest 会在 session finish 阶段等待 `tempfile.mkdtemp` 创建缓存目录，因此验证命令显式关闭了 cache provider。

## 与计划的偏差

- 计划中的核心文件都已实现；额外增加了测试与 `.gitignore`。
- 原计划未明确提出幂等要求，实际将 ChromaDB `add` 改为 `upsert`，避免重复索引同一论文时报 ID 冲突。
- 本机 `bolt://localhost:7687` 未启动，未进行真实 Neo4j 写入验证；测试通过 fake driver 覆盖了查询与写入行为。

## 遗留问题

| 级别 | 描述 |
|---|---|
| P2 | 本机未启动 Neo4j，无法进行真实实例集成验证；运行服务前需启动 Neo4j 并配置 `.env` |
| P2 | `GET /api/papers` 仍是阶段 1 stub，上传列表需要后续阶段补全 |
| P2 | 本机 pytest cache provider 在收尾阶段可能卡在 `tempfile.mkdtemp`；本地验证需加 `-p no:cacheprovider` |

## 下一阶段就绪状态

阶段 4（实验建议 Agent）已在代码层面具备输入条件：可通过 `GraphStore` 与 `VectorStore` 组合语义检索和图谱多跳上下文。开始前应先补一份阶段 4 规划，明确查询、上下文组装和报告生成的 API 契约。
