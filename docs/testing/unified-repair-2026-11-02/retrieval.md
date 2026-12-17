# 统一评测：真实混合检索、引用与 Postgres 图谱

开始：2026-11-02T16:33:49.881712+08:00
结束：2026-11-02T16:33:55.233790+08:00

状态：passed

真实 PostgreSQL、Qdrant、Embedding 与 HTTP MCP；不调用聊天模型或外部搜索。
显式 seed 三篇合成文本（每篇一个片段）和三个预先固定主题查询，绕过 PDF 解析/标签抽取；仅用于集成和小样本规则检查。

Recall@3：100.00%；Top1：3/3。
没有进行真实论文相关性、压力测试、费用或 P95 验收。Embedding token 用量未知。

| 查询 | 目标文档 | Top1 | Recall@3 | HTTP MCP 耗时 ms |
|---|---|---:|---:|---:|
| dense BM25 reciprocal rank fusion hybrid retrieval | unified-synthetic-hybrid-2581bca6-5ed3-4441-b981-58391095d916 | 1 | 1 | 660.661 |
| molecular property prediction graph neural network atoms bonds | unified-synthetic-molecule-2581bca6-5ed3-4441-b981-58391095d916 | 1 | 1 | 358.931 |
| LoRA low rank adapters parameter efficient language model fine tuning | unified-synthetic-lora-2581bca6-5ed3-4441-b981-58391095d916 | 1 | 1 | 345.075 |

| 检查 | 结果 | 耗时 ms |
|---|---|---:|
| seed_three_synthetic_papers_real_embeddings | passed | 1516.724 |
| real_mcp_discovery_contracts | passed | 178.867 |
| hybrid_paper_search_hybrid | passed | 660.726 |
| both_real_retrieval_branches_hybrid | passed | 169.56 |
| hybrid_paper_search_molecule | passed | 358.97 |
| both_real_retrieval_branches_molecule | passed | 166.959 |
| hybrid_paper_search_lora | passed | 345.119 |
| both_real_retrieval_branches_lora | passed | 163.722 |
| mcp_search_chunks_scoped_and_citable | passed | 335.758 |
| mcp_read_chunk_exact_source | passed | 169.569 |
| mcp_get_chunk_context | passed | 192.05 |
| mcp_paper_read_source_hash | passed | 178.492 |
| mcp_postgres_graph_nonempty_real_relations | passed | 194.028 |
| mcp_wrong_user_run_denied | passed | 134.375 |
| mcp_external_search_option_denied | passed | 151.614 |

测试夹具 Run 持有自身用户的真实 execution advisory lease，完成后通过事务状态入口取消并释放；没有执行 Agent 模型图。
合成论文保留在本次独立库和 collection 供后续端到端 Query 使用，未删除其他测试数据。全文、来源 SHA-256、候选数、MCP operation_id、原始引用、图边和权限拒绝见 retrieval-results.json。
