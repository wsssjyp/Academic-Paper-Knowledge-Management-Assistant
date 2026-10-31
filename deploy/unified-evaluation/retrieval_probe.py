"""Real three-document retrieval/MCP fixture in the unified acceptance container."""
from __future__ import annotations

import asyncio
from datetime import datetime
import hashlib
import json
from pathlib import Path
import time
from uuid import uuid4
from zoneinfo import ZoneInfo

OUT = Path("/evaluation-output")
DATA = [
    {"key": "hybrid", "title": "Synthetic Evaluation: Dense BM25 Hybrid Retrieval",
     "query": "dense BM25 reciprocal rank fusion hybrid retrieval",
     "content": "SYNTHETIC TEST FIXTURE, NOT A REAL PAPER. Hybrid information retrieval combines dense semantic embeddings and BM25 sparse keyword retrieval. Reciprocal rank fusion merges the dense and sparse ranked lists to select citable paper chunks. This fixture reports no measured research result.",
     "direction": "Unified synthetic information retrieval", "method": "Unified synthetic reciprocal rank fusion"},
    {"key": "molecule", "title": "Synthetic Evaluation: Molecular Graph Neural Networks",
     "query": "molecular property prediction graph neural network atoms bonds",
     "content": "SYNTHETIC TEST FIXTURE, NOT A REAL PAPER. Graph neural networks predict molecular properties from atoms and chemical bonds. Message passing aggregates neighboring atom features into a molecular representation for property prediction. This fixture reports no measured research result.",
     "direction": "Unified synthetic molecular learning", "method": "Unified synthetic molecular message passing"},
    {"key": "lora", "title": "Synthetic Evaluation: Low Rank Adapter Fine Tuning",
     "query": "LoRA low rank adapters parameter efficient language model fine tuning",
     "content": "SYNTHETIC TEST FIXTURE, NOT A REAL PAPER. LoRA low rank adapters support parameter efficient fine tuning of language models. The pretrained backbone is frozen while trainable low rank matrices adapt attention weights with fewer trainable parameters. This fixture reports no measured research result.",
     "direction": "Unified synthetic efficient finetuning", "method": "Unified synthetic low rank adapters"},
]


async def main():
    from sqlalchemy import text
    from app.config import settings
    from app.db import session_scope, lease_engine, close_db
    from app.models.orm import User, Thread, Run
    from app.models.paper import ParsedPaper, TagSet
    from app.repositories.paper import paper_repository
    from app.services.vector_store import vector_store
    from app.agent.mcp.client import MCPClientManager
    from app.agent.tools.capabilities import ToolContext
    from app.mcp_tools.contracts import CONTRACTS, ToolFailure
    from app.agent.state.definitions import RunEvent
    from app.agent.state.lifecycle import initialize_run, transition_run
    from app.repositories.conversation import conversation_repository

    assert settings.postgres_url.endswith("/unified_acceptance"), "Dedicated database required"
    assert settings.qdrant_collection == "recent_smoke_papers", "Dedicated stack collection required"
    assert settings.qdrant_url == "http://qdrant:6333", "Dedicated stack Qdrant required"
    assert OUT.exists() and str(Path(settings.sandbox_storage_root)).find("paper-unified-evaluation-20261031") >= 0
    identifier = str(uuid4())
    report = {"evaluation_mode": "real_embedding_qdrant_postgres_http_mcp", "fixture_id": identifier,
        "started_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), "status": "running",
        "chat_model_called": False, "external_search_called": False, "checks": [], "papers": [],
        "queries_predeclared": [{"key": row["key"], "query": row["query"]} for row in DATA],
        "embedding_model": settings.embedding_model, "embedding_token_usage": None,
        "embedding_usage_reason": "Production vector-store abstraction returns vectors only; provider token usage is not retained.",
        "limitations": ["Three synthetic documents and three fixed queries, not a representative paper-relevance benchmark.",
                        "Source PDFs, PDF parsing and tag extraction are bypassed by explicit seed fixtures.",
                        "HTTP MCP and real vector/database reads are tested independently of the LLM Agent loop.",
                        "Latency is one observation per query/tool; no workload P95 or throughput claim."]}

    def save():
        (OUT / "retrieval-results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")

    async def check(name, action):
        clock = time.monotonic()
        try:
            detail = await action()
            row = {"name": name, "status": "passed", "detail": detail}
        except Exception as exc:
            row = {"name": name, "status": "failed", "error": type(exc).__name__ + ": " + str(exc)[:2200]}
        row["elapsed_ms"] = round((time.monotonic() - clock) * 1000, 3)
        report["checks"].append(row)
        save()
        print(json.dumps({key: row[key] for key in ("name", "status", "elapsed_ms")}), flush=True)
        return row.get("detail")

    async def seeded():
        for row in DATA:
            paper_id = "unified-synthetic-" + row["key"] + "-" + identifier
            sha = hashlib.sha256(row["content"].encode()).hexdigest()
            paper = ParsedPaper(paper_id=paper_id, title=row["title"],
                filename="explicit-synthetic-" + row["key"] + ".txt", dedup_key=paper_id,
                file_hash=sha, abstract=row["content"], full_text=row["content"], chunks=[row["content"]],
                chunk_metadata=[{"page_start": 1, "page_end": 1, "section": "Synthetic fixture",
                                 "source_kind": "synthetic_evaluation", "fixture_id": identifier}],
                tags=TagSet(directions=[row["direction"]], proposed_methods=[row["method"]]))
            async with session_scope() as session:
                stored = await paper_repository.upsert_paper(session, paper)
                await paper_repository.replace_chunks(session, paper)
                await paper_repository.replace_relations(session, stored, paper.tags)
                await vector_store.index_paper(session, paper)
            row["paper_id"] = paper_id
            report["papers"].append({"paper_id": paper_id, "title": paper.title, "kind": "synthetic_evaluation",
                "source_id": identifier + ":" + row["key"], "source_content_sha256": sha,
                "content": row["content"], "filename": paper.filename,
                "direction": row["direction"], "method": row["method"]})
            save()
        return {"count": len(report["papers"]), "kind": "synthetic_evaluation", "real_embedding_and_indexing": True}

    fixture_active = False
    try:
        if await check("seed_three_synthetic_papers_real_embeddings", seeded) is None:
            report["status"] = "failed"
            return
        async with lease_engine.connect() as lease:
            lock_key = "agent:user-execution:" + identifier
            locked = bool((await lease.execute(text("SELECT pg_try_advisory_lock(hashtextextended(:key, 0))"), {"key": lock_key})).scalar())
            assert locked, "Isolated fixture user execution lease unavailable"
            try:
                async with session_scope() as session:
                    session.add(User(id=identifier, display_name="Unified synthetic MCP retrieval fixture"))
                    await session.flush()
                    thread = Thread(id=identifier, user_id=identifier, next_run_sequence=2)
                    session.add(thread)
                    await session.flush()
                    run = Run(id=identifier, thread_id=identifier, user_id=identifier, queue_sequence=1,
                        lifecycle_revision=0, mode="complex", input_json={"goal": "search read analyse synthetic papers",
                            "research_options": {"allow_external_search": False, "retrieval_top_k": 3}}, state_json={})
                    session.add(run)
                    await initialize_run(session, thread, run)
                    await transition_run(session, identifier, RunEvent.CLAIM)
                fixture_active = True
                report["run_fixture"] = {"run_id": identifier, "thread_id": identifier, "user_id": identifier,
                    "status": "running", "execution_lease_held": True, "no_agent_or_chat_model_invocation": True}
                manager = MCPClientManager()
                async def discover():
                    tools = await manager.discover()
                    assert set(tools) == set(CONTRACTS)
                    return {"tool_count": len(tools), "protocol": "real HTTP MCP"}
                await check("real_mcp_discovery_contracts", discover)

                def context(call, **values):
                    return ToolContext(run_id=identifier, user_id=identifier, thread_id=identifier,
                        tool_call_id=call, allowed_tools=list(CONTRACTS), **values)

                async def invoke(tool, args, call):
                    output = await manager.execute(tool, CONTRACTS[tool].args(**args), context(call))
                    assert output.get("operation_id"), "Missing durable MCP operation identity"
                    assert output.get("evidence"), "Missing citable evidence"
                    return output

                report["retrieval_queries"] = []
                for row in DATA:
                    async def query_case(row=row):
                        clock = time.monotonic()
                        output = await invoke("paper_search", {"query": row["query"], "k": 3}, "search-" + row["key"])
                        elapsed = round((time.monotonic() - clock) * 1000, 3)
                        ids = [item["paper_id"] for item in output["results"]]
                        hit3 = row["paper_id"] in ids[:3]
                        top1 = bool(ids and ids[0] == row["paper_id"])
                        result = {"query": row["query"], "expected_paper_id": row["paper_id"],
                            "returned_paper_ids": ids, "recall_at_3": int(hit3), "top1_hit": int(top1),
                            "elapsed_ms": elapsed, "evidence": output["evidence"], "operation_id": output["operation_id"]}
                        report["retrieval_queries"].append(result)
                        assert hit3 and top1, result
                        return result
                    await check("hybrid_paper_search_" + row["key"], query_case)

                    async def branches(row=row):
                        dense = await vector_store._dense_search(row["query"], 20, None)
                        async with session_scope() as session:
                            sparse = await vector_store._sparse_search(session, row["query"], 20, None)
                        assert dense and sparse, {"dense": len(dense), "sparse": len(sparse)}
                        assert any(item["paper_id"] == row["paper_id"] for item in dense)
                        assert any(item["paper_id"] == row["paper_id"] for item in sparse)
                        return {"dense_candidates": len(dense), "sparse_candidates": len(sparse),
                                "expected_in_dense": True, "expected_in_sparse": True}
                    await check("both_real_retrieval_branches_" + row["key"], branches)

                first = DATA[0]
                pid, chunk_id = first["paper_id"], first["paper_id"] + ":c0000"
                async def chunks():
                    output = await invoke("search_chunks", {"query": first["query"], "paper_id": pid, "k": 3}, "chunks")
                    assert any(item["chunk_id"] == chunk_id for item in output["chunks"])
                    assert all(item["paper_id"] == pid for item in output["chunks"])
                    return output
                await check("mcp_search_chunks_scoped_and_citable", chunks)
                async def exact_chunk():
                    output = await invoke("read_chunk", {"chunk_id": chunk_id}, "read-chunk")
                    assert output["chunk"]["content"] == first["content"]
                    assert any(item.get("paper_id") == pid and item.get("snippet") == first["content"] for item in output["evidence"])
                    return output
                await check("mcp_read_chunk_exact_source", exact_chunk)
                async def chunk_context():
                    output = await invoke("get_chunk_context", {"chunk_id": chunk_id, "radius": 1}, "chunk-context")
                    assert any(item["chunk_id"] == chunk_id for item in output["chunks"])
                    return output
                await check("mcp_get_chunk_context", chunk_context)
                async def paper_read():
                    output = await invoke("paper_read", {"paper_id": pid}, "paper-read")
                    assert output["paper"]["paper_id"] == pid and output["paper"]["file_hash"] == report["papers"][0]["source_content_sha256"]
                    return output
                await check("mcp_paper_read_source_hash", paper_read)
                async def graph():
                    output = await invoke("postgres_graph_query", {"paper_id": pid, "depth": 2}, "graph")
                    assert output["graph"]["edges"]
                    assert {"BELONGS_TO", "PROPOSES"} <= {edge["type"] for edge in output["graph"]["edges"]}
                    return output
                await check("mcp_postgres_graph_nonempty_real_relations", graph)
                async def wrong_user():
                    ctx = context("wrong-user")
                    ctx.user_id = str(uuid4())
                    try:
                        await manager.execute("paper_read", CONTRACTS["paper_read"].args(paper_id=pid), ctx)
                    except ToolFailure as exc:
                        assert exc.code == "forbidden", exc.code
                        return {"error_code": exc.code, "denied": True}
                    raise AssertionError("Cross-user Run executed business tool")
                await check("mcp_wrong_user_run_denied", wrong_user)
                async def external_denied():
                    try:
                        await manager.execute("external_paper_search", CONTRACTS["external_paper_search"].args(query="must not execute"), context("external-denied"))
                    except ToolFailure as exc:
                        assert exc.code == "forbidden", exc.code
                        return {"error_code": exc.code, "denied": True, "external_provider_not_called": True}
                    raise AssertionError("Disabled external search executed")
                await check("mcp_external_search_option_denied", external_denied)
            finally:
                if fixture_active:
                    async with session_scope() as session:
                        await transition_run(session, identifier, RunEvent.CANCEL)
                        await conversation_repository.release_run(session, identifier)
                    report["fixture_cleanup"] = {"run_status": "cancelled", "execution_lease_released": True,
                        "papers_retained": True, "other_data_modified": False}
                await lease.execute(text("SELECT pg_advisory_unlock(hashtextextended(:key, 0))"), {"key": lock_key})
    except Exception as exc:
        report["fatal_error"] = type(exc).__name__ + ": " + str(exc)[:2500]
    finally:
        queries = report.get("retrieval_queries", [])
        report["metrics"] = {"planned_query_count": 3, "observed_query_count": len(queries),
            "recall_at_3": sum(row["recall_at_3"] for row in queries) / 3,
            "top1_hit_count": sum(row["top1_hit"] for row in queries),
            "top1_accuracy": sum(row["top1_hit"] for row in queries) / 3,
            "query_latency_ms": [row["elapsed_ms"] for row in queries]}
        report["counts"] = {status: sum(row["status"] == status for row in report["checks"]) for status in ("passed", "failed")}
        report["status"] = "failed" if report.get("fatal_error") or report["counts"]["failed"] else "passed"
        report["finished_at"] = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
        save()
        lines = ["# 统一评测：真实混合检索、引用与 Postgres 图谱", "",
                 f"开始：{report['started_at']}", f"结束：{report['finished_at']}", "",
                 "状态：" + report["status"], "",
                 "真实 PostgreSQL、Qdrant、Embedding 与 HTTP MCP；不调用聊天模型或外部搜索。",
                 "显式 seed 三篇合成文本（每篇一个片段）和三个预先固定主题查询，绕过 PDF 解析/标签抽取；仅用于集成和小样本规则检查。", "",
                 f"Recall@3：{report['metrics']['recall_at_3']:.2%}；Top1：{report['metrics']['top1_hit_count']}/3。",
                 "没有进行真实论文相关性、压力测试、费用或 P95 验收。Embedding token 用量未知。", "",
                 "| 查询 | 目标文档 | Top1 | Recall@3 | HTTP MCP 耗时 ms |", "|---|---|---:|---:|---:|"]
        for row in queries:
            lines.append(f"| {row['query']} | {row['expected_paper_id']} | {row['top1_hit']} | {row['recall_at_3']} | {row['elapsed_ms']} |")
        lines += ["", "| 检查 | 结果 | 耗时 ms |", "|---|---|---:|"]
        for row in report["checks"]:
            lines.append(f"| {row['name']} | {row['status']} | {row['elapsed_ms']} |")
        lines += ["", "测试夹具 Run 持有自身用户的真实 execution advisory lease，完成后通过事务状态入口取消并释放；没有执行 Agent 模型图。",
                  "合成论文保留在本次独立库和 collection 供后续端到端 Query 使用，未删除其他测试数据。全文、来源 SHA-256、候选数、MCP operation_id、原始引用、图边和权限拒绝见 retrieval-results.json。", ""]
        (OUT / "retrieval.md").write_text("\n".join(lines), encoding="utf-8")
        await vector_store._embedding_client.close()
        vector_store._client.close()
        await close_db()
        print(json.dumps({"status": report["status"], "metrics": report["metrics"], "counts": report["counts"]}), flush=True)


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), timeout=300))
