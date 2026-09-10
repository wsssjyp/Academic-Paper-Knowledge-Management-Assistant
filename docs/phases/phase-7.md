# 阶段 7 完成总结 — Qdrant 混合检索升级

**完成日期**：2026-09-10

**Planner**：`docs/plans/phase-7.md`

## 阶段概述

本阶段将检索后端从 ChromaDB 单一稠密向量升级为 Qdrant 单稠密 + BM25 稀疏混合检索。索引文本统一为 `title + abstract`，查询阶段并行执行 dense 与 BM25 检索，并用 RRF 融合排名。稠密模型使用阿里云百炼 `qwen3.7-text-embedding-flash`，向量维度在启动时动态探测，也可通过 `EMBEDDING_DIM` 覆盖。

BM25 统计以 JSON 持久化，只保存全局文档频率、token ID 和 `chunk_id → unique_tokens` 映射，不保存完整倒排表。写入时使用临时文件 + `os.replace` 原子落盘；启动时比较 Qdrant 文档 ID 与 BM25 统计，数量或 ID 不一致时自动从 Qdrant payload 重建。并发上传由进程内写锁保护。

## 实际实现的文件清单

| 文件 | 说明 |
|---|---|
| `backend/app/services/bm25_index.py` | 新增 BM25 统计、分词、sparse vector、原子持久化 |
| `backend/app/services/vector_store.py` | 改写为 Qdrant dense + sparse 存储、混合检索、RRF、单路降级 |
| `backend/app/config.py` | 增加 DeepSeek embedding、Qdrant、BM25 配置 |
| `backend/app/models/recommendation.py` | `RecommendationSource.distance` 改为 `rank + score` |
| `backend/app/routers/recommendations.py` | 调用 `hybrid_search` 并传递融合排名 |
| `backend/app/routers/papers.py` | 更新 Qdrant 写入日志 |
| `backend/app/main.py` | 启动时初始化 Qdrant，失败记录错误但不阻断服务 |
| `backend/pyproject.toml` | 移除 ChromaDB，增加 `qdrant-client` |
| `backend/.env.example` | 增加 embedding、Qdrant、BM25 环境变量 |
| `backend/.gitignore` | 忽略 `backend/data/` |
| `backend/tests/test_bm25_index.py` | 新增 BM25 统计与原子写测试 |
| `backend/tests/test_vector_store.py` | 改写为 Qdrant 混合检索 fake client 测试 |
| `backend/tests/test_qdrant_integration.py` | 可选真实 Qdrant 集成测试，默认跳过 |
| `backend/tests/test_embedding_api.py` | 可选真实 embedding API 可用性测试，默认跳过 |
| `backend/tests/test_recommendation_api.py` | 更新混合检索与来源字段断言 |
| `backend/tests/test_recommendation_agent.py` | 更新来源字段 fixture |
| `frontend/src/types.ts` | 同步 `rank + score` |
| `frontend/src/components/RecommendationPanel.tsx` | 来源展示改为名次和综合分 |
| `docker-compose.yml` | 新增 Qdrant 单节点服务与持久化卷 |
| `docs/plans/phase-7.md` | 阶段规划文档 |
| `README.md` / `AGENTS.md` | 更新架构、启动方式和阶段状态 |

## 偏离规划的地方

- 计划中提到 Qdrant 原生 hybrid query，实际采用两次独立 `query_points` + 本地 RRF。这样可以实现已确认的“单路失败自动降级”，并让融合逻辑直接单元测试。
- `delete_paper` 已在向量存储层实现，但当前产品没有删除 API，因此没有新增对应路由。
- 旧 ChromaDB 数据不做迁移；按用户确认，后续重新上传论文并在 Qdrant 重建索引。

## 遗留问题

| 级别 | 描述 | 责任角色 |
|---|---|---|
| P2 | 尚未提供真实 DeepSeek embedding + Qdrant Docker 的自动化集成测试，目前使用 fake client 覆盖核心逻辑 | Backend |
| P2 | BM25 JSON 在词表规模达到几十万 token 后需要迁移到 SQLite | Backend |
| P3 | 当前 BM25 只做英文 lower-case 分词，未加入 stemming 或中文分词 | Backend |
| P2 | 真实上传后需要手动确认 DeepSeek embedding API 的模型名和维度 | Backend |

## 下一阶段就绪状态

后端和前端构建已通过，单元测试覆盖 BM25 统计、Qdrant 写入、混合融合和单路降级。启动 Qdrant Docker、配置 DeepSeek embedding 后即可重新上传论文验证真实链路。

## 验证结果

- 后端测试：`44 passed, 1 skipped, 3 warnings`
  - `python -m pytest tests -q -p no:langsmith -p no:cacheprovider --disable-warnings`
  - 跳过的测试为可选真实 Qdrant 集成测试，设置 `RUN_QDRANT_INTEGRATION=1` 后启用
  - 跳过项同时包含可选 embedding API 可用性测试，设置 `RUN_EMBEDDING_API_TEST=1` 后启用
- 前端构建：`npm run build` 通过
- Qdrant 集成验证：待本机 Docker 启动后手动执行
