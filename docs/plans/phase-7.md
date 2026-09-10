# 阶段 7 规划 — Qdrant 混合检索升级

## 目标

将原有 ChromaDB 单稠密向量检索升级为 Qdrant dense + BM25 sparse 混合检索，并在查询阶段使用 RRF 融合排名。

## API 契约

`POST /api/recommendations` 的请求保持不变：

```json
{
  "query": "string",
  "top_k": 5
}
```

响应的 `sources` 元素由：

```json
{"paper_id": "string", "title": "string", "distance": 0.0}
```

改为：

```json
{"paper_id": "string", "title": "string", "rank": 1, "score": 0.032}
```

## 检索设计

- 向量库：Qdrant 单节点，collection 名 `papers`。
- 稠密向量：阿里云百炼 `qwen3.7-text-embedding-flash`，维度运行时探测。
- 稀疏向量：英文 BM25，索引文本 `title + abstract`。
- 融合：RRF，k=60。
- 降级：dense 和 BM25 独立执行，一路失败使用另一路，双路失败返回 404。

## BM25 状态

- 持久化全局 DF、token ID、`chunk_id → unique_tokens` 和文档长度。
- 临时文件 + `os.replace` 原子写。
- 启动时用 Qdrant 文档 ID 校验统计，不一致时重建。
- 写入使用进程内锁；写/删后全量重算 sparse vector。

## 后端任务

1. 增加 embedding、Qdrant、BM25 配置。
2. 新增 BM25 统计模块。
3. 重写向量存储为 Qdrant dense + sparse。
4. 更新推荐接口和 Pydantic 来源模型。
5. 增加单元测试与可选 Qdrant 集成测试。

## 前端任务

1. 更新 `RecommendationSource` 类型。
2. 来源列表展示排名和融合分。

## 验证标准

- 后端单元测试通过。
- 前端 `npm run build` 通过。
- Docker Qdrant 启动后，集成测试可通过 `RUN_QDRANT_INTEGRATION=1` 执行。
