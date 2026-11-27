# 论文关系与 Embedding 入库修复

日期：2026-11-03。代码修复及定向验证通过；真实论文完整上传验收待重跑。

## 关系唯一约束冲突

- `PaperRepository.replace_relations` 按实际存储的端点名称（含 200 字符截断）聚合关系。
- 同一方法改进边的不同描述全部保留在 `metadata.sources[paper_id]`，不按描述创建重复边。
- 使用 PostgreSQL `ON CONFLICT` 原子更新关系；JSONB 合并保留其他论文的来源和已有元数据，包括兼容用的 `description`。
- 同一论文重试替换自身来源列表，不反复追加；方向和方法节点也采用冲突安全插入。
- 不删除唯一约束，不需要迁移。历史来源缺失不凭空补造；本次未执行历史关系清理。

## Embedding 批量超限

- `embedding_batch_size` 默认从 32 调整为 20，并要求大于零。
- 新增 `embedding_max_batch_size`，默认 20；实际每批为两者最小值，旧部署显式设置 32 仍被拆批。
- 供应商上限不同可显式配置，不根据模型名猜测限制。
- 按响应 index 恢复输入顺序；返回数量、索引重复或缺失会明确失败，避免向量错配。
- 批量回归：45 条按 20、20、5 请求。未截断输入或绕过上传流程。

## 验证

专用临时 `postgres:16-alpine` 容器，随机宿主端口、随机测试 schema，无原应用数据库回退，无应用卷挂载。

```powershell
python -m pytest backend/tests/test_ingestion_relations.py backend/tests/test_ingestion_batching.py backend/tests/test_structured_chunk_evidence.py backend/tests/test_mineru_ingestion.py backend/tests/test_tag_extraction.py backend/tests/test_config.py -q
```

结果：39 passed，13.51 秒；1 条既有 Qdrant HTTP/API key 警告。`git diff --check` 通过。

真实 PostgreSQL 回归覆盖：同边不同描述、重复重试、不同论文并发写入、并发创建新方法节点、来源合并和旧元数据保留。测试使用显式 `TEST_INGESTION_POSTGRES_URL`，缺少专用 DSN 时跳过，不把跳过计为通过。

## 边界

未重跑真实论文完整上传、解析、模型标签及向量索引；未修改原测评证据和失败成绩。尚不能据此宣布 DPR、MPNN 等论文 ready，也没有新增完整入库耗时数据。未部署普通应用、迁移数据库或切换已有数据；阶段 18–26 状态不变。
