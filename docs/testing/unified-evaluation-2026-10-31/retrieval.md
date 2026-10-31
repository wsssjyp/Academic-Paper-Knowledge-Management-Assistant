# 统一评测：真实混合检索、引用与 Postgres 图谱

开始：2026-10-31T23:02:45.386672+08:00
结束：2026-10-31T23:02:51.179237+08:00

结果：15 passed，0 failed。

使用真实PostgreSQL、Qdrant、Embedding和HTTP MCP；未调用聊天模型或外部搜索。显式seed三篇合成文本，每篇一个片段；绕过PDF解析与标签抽取。
三个预先固定查询：Recall@3 = 3/3，Top1 = 3/3。仅为小合成集集成验证，不代表真实论文语义质量。Embedding token用量未知。

| 查询 | Top1 | Recall@3 | HTTP MCP耗时ms |
|---|---:|---:|---:|
| dense BM25 reciprocal rank fusion hybrid retrieval | 1 | 1 | 577.018 |
| molecular property prediction graph neural network atoms bonds | 1 | 1 | 378.784 |
| LoRA low rank adapters parameter efficient language model fine tuning | 1 | 1 | 428.72 |

| 双路候选检查 | Dense数 | Sparse数 |
|---|---:|---:|
| both_real_retrieval_branches_hybrid | 3 | 2 |
| both_real_retrieval_branches_molecule | 3 | 1 |
| both_real_retrieval_branches_lora | 3 | 2 |

| 检查 | 结果 | 耗时ms |
|---|---|---:|
| seed_three_synthetic_papers_real_embeddings | passed | 1697.775 |
| real_mcp_discovery_contracts | passed | 286.473 |
| hybrid_paper_search_hybrid | passed | 577.332 |
| both_real_retrieval_branches_hybrid | passed | 150.075 |
| hybrid_paper_search_molecule | passed | 378.858 |
| both_real_retrieval_branches_molecule | passed | 139.846 |
| hybrid_paper_search_lora | passed | 428.796 |
| both_real_retrieval_branches_lora | passed | 144.774 |
| mcp_search_chunks_scoped_and_citable | passed | 337.982 |
| mcp_read_chunk_exact_source | passed | 229.741 |
| mcp_get_chunk_context | passed | 259.264 |
| mcp_paper_read_source_hash | passed | 239.75 |
| mcp_postgres_graph_nonempty_real_relations | passed | 239.175 |
| mcp_wrong_user_run_denied | passed | 121.871 |
| mcp_external_search_option_denied | passed | 102.477 |

真实图查询返回BELONGS_TO与PROPOSES关系。精确原文、来源哈希、片段上下文、引用、跨用户Run拒绝和禁用外部搜索均已通过。
测试Run仅作为MCP集成夹具，持有随机用户自己的执行租约，完成后通过状态入口取消并释放。合成论文保留供主流程测试，未删除他人数据。
本轮没有真实论文相关性质量、负载、P95、完整PDF入库或模型答案质量结论；原始来源/引用/图边及operation_id见retrieval-results.json。
