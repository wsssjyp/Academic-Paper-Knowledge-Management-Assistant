"""Run a paired four-arm cross-paper development evaluation on an isolated corpus."""

import argparse
import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
from time import monotonic

from openai import AsyncOpenAI
from sqlalchemy import select

from app.agent.subagents.crosspaper import assessment_messages, parse_assessment
from app.agent.tools.capabilities import ToolContext
from app.config import settings
from app.db import close_db, session_scope
from app.maintenance.graph_eval import Dataset, score_case, validate_corpus, verify_review_sources
from app.mcp_tools.arguments import ChunkSearchArgs
from app.mcp_tools.business import _search_chunks
from app.models.orm import Paper, PaperChunk
from app.services.crosspaper_evidence import EvidencePlan, FINAL_CHARS, TOP_K, retrieve_evidence
from app.services.graph_generation import active_generation
from app.services.graph_retrieval import SEARCHABLE_STATUSES
from scripts.phase27_crosspaper_answers import citation_coverage
from scripts.phase27_quality_pilot import answer

VARIANTS = ("baseline", "selection", "followup", "combined")


async def request(client, messages, *, max_tokens=4096):
    response = await client.chat.completions.create(model=settings.chat_model, temperature=0,
        max_tokens=max_tokens, response_format={"type": "json_object"}, messages=messages)
    choice = response.choices[0]
    if choice.finish_reason != "stop" or not choice.message.content:
        raise ValueError("Incomplete evaluation model reply")
    return choice.message.content


async def requirements(client, question, catalog):
    content = await request(client, [
        {"role": "system", "content": (
            "把问题拆成需要原文支持的事实。只使用问题和现有论文元数据。用可能出现在原文中的英文检索词。"
            "优先保留 2 到 4 个核心事实。同一段原文支持的事实可复用查询。"
            "查询包含所问字段的具体术语（例如训练迭代数用 training schedule、iterations、training split）。"
            "如果只需对照两个已查事实作推论，直接查证这两个事实。"
            "每个需求写一个具体的 fact 和独立的 query。问题点名的论文使用目录中的真实 paper_id；"
            "综述、原论文或方法名称和目录标题可对应，通过目录解析。发现关联来源可省略 paper_id。"
            "仅方法演进、继承或跨论文推断需要连接证据时设 bridge=true，简单对比为 false。"
            '返回 JSON {"question":"原问题","needs":[{"fact":"需求","query":"检索式","paper_id":null,"bridge":false}]}。'
        )},
        {"role": "user", "content": json.dumps({"question": question, "catalog": catalog}, ensure_ascii=False)},
    ])
    plan = EvidencePlan.model_validate_json(content)
    ids = {row["paper_id"] for row in catalog}
    if any(need.paper_id is not None and need.paper_id not in ids for need in plan.needs):
        raise ValueError("Planner used a paper ID absent from available metadata")
    return plan.model_copy(update={"question": question})


async def grade(client, question, rubric, result, sources):
    if not result.get("reference_valid"):
        return {"verdict": "fail", "misattributions": None, "reason": "Invalid answer references"}
    content = await request(client, [
        {"role": "system", "content": (
            '检查回答，返回 JSON {"verdict":"pass|partial|fail","misattributions":0,"reason":"说明"}。'
            "逐个对照问题和评分要点。只有回答正确且实际引用原文支持所有必须事实时 pass。"
            "正确说明部分事实或缺口为 partial；核心错误或归属错误为 fail。"
            "把论文甲的事实归给论文乙计入 misattributions；只缺证据或缺回答不算归属错误。"
            "允许来源原文语义等效。不能凭评分要点替回答补证。"
        )},
        {"role": "user", "content": json.dumps({"question": question, "rubric": rubric,
            "answer": result["answer"], "cited_sources": sources}, ensure_ascii=False)},
    ])
    value = json.loads(content)
    if value.get("verdict") not in {"pass", "partial", "fail"} or type(value.get("misattributions")) is not int:
        raise ValueError("Invalid preliminary grading result")
    return value


def summarize(rows):
    summary = {}
    for variant in VARIANTS:
        data = [row["variants"][variant] for row in rows if variant in row["variants"]]
        scored = [row for row in data if "retrieval" in row]
        grading = [row["preliminary_grade"] for row in data if "preliminary_grade" in row]
        times = sorted(row["elapsed_ms"] for row in data if "elapsed_ms" in row)
        summary[variant] = {"cases": len(rows), "errors": len(rows) - len(grading),
            "all_required_papers": sum(row["retrieval"]["all_required_papers_retrieved"] for row in scored),
            "complete_gold_evidence": sum(row["retrieval"]["complete_evidence"] for row in scored),
            "mean_gold_recall_at_4": sum(row["retrieval"]["recall"] for row in scored) / len(scored) if scored else None,
            "results": {key: sum(row["verdict"] == key for row in grading) for key in ("pass", "partial", "fail")},
            "misattributions": sum(row["misattributions"] or 0 for row in grading),
            "search_calls": sum(len(row["trace"]["queries"]) for row in scored),
            "assessment_calls": sum(row["trace"]["model_calls"] for row in scored),
            "answer_calls": sum(len(row.get("answer", {}).get("attempts", [])) for row in data),
            "dense_query_attempts": sum(call.get("dense_query_attempts", 0) for row in scored for call in row["trace"]["queries"]),
            "rerank_requests": sum((call.get("rerank") or {}).get("status") in {"applied", "degraded"}
                                   for row in scored for call in row["trace"]["queries"]),
            "p95_ms": times[math.ceil(len(times) * .95) - 1] if times else None}
    return summary


async def run(dataset, review, output, *, concurrency=2):
    digest = hashlib.sha256(dataset.model_dump_json().encode()).hexdigest()
    if review["dataset_sha256"] != digest:
        raise ValueError("Review and dataset fingerprints differ")
    rubrics = {row["case_id"]: row for row in review["cases"]}
    if set(rubrics) != {case.id for case in dataset.cases} or any(not c.required_paper_ids for c in dataset.cases):
        raise ValueError("All cases need cross-paper labels and a rating rubric")
    await validate_corpus(dataset)
    await verify_review_sources(review)
    async with session_scope() as session:
        columns = await session.execute(select(Paper.paper_id, Paper.title, Paper.abstract)
            .where(Paper.status.in_(SEARCHABLE_STATUSES)).order_by(Paper.paper_id))
        catalog = [{"paper_id": pid, "title": title, "abstract": (abstract or "")[:600]}
                   for pid, title, abstract in columns]
        generation = await active_generation(session)
    report = {"status": "running", "dataset_sha256": digest, "generation": generation,
        "top_k": TOP_K, "context_chars": FINAL_CHARS, "retrieval_mode": settings.retrieval_mode,
        "rerank": {"enabled": settings.rerank_enabled, "model": settings.rerank_model,
                   "candidate_limit": settings.rerank_candidate_limit},
        "chat_model": settings.chat_model, "grading": "model_preliminary_pending_independent_review",
        "p95_basis": "measured stages with paired first-pass reuse; excludes grading and shared planning",
        "cases": [{"id": case.id, "variants": {}} for case in dataset.cases]}

    def save():
        report["summary"] = summarize(report["cases"])
        pending = output.with_suffix(output.suffix + ".tmp")
        pending.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(output)

    save()
    slots = asyncio.Semaphore(concurrency)
    async with AsyncOpenAI(api_key=settings.resolved_chat_api_key, base_url=settings.chat_base_url,
                           timeout=55, max_retries=0) as client:
        async def evaluate(case, target):
            async with slots:
                try:
                    plan = await requirements(client, case.query, catalog)
                    target["plan"] = plan.model_dump()
                except Exception as exc:
                    target["plan_error"] = type(exc).__name__
                    save()
                    return

                search_cache, assessment_cache = {}, {}
                stage_ms = []

                async def search(*, query, paper_id, bridge, index):
                    del index
                    key = (query, paper_id, bridge)
                    if key not in search_cache:
                        start = monotonic()
                        async with asyncio.timeout(30):
                            data = await _search_chunks(ChunkSearchArgs(query=query, paper_id=paper_id, k=TOP_K,
                                candidate_pool=True, bridge=bridge), ToolContext(research_graph_generation=generation))
                        search_cache[key] = data, round((monotonic() - start) * 1000)
                    data, elapsed = search_cache[key]
                    stage_ms.append(elapsed)
                    return data

                async def assess(plan, visible, previous):
                    messages = [{"role": "system" if msg.type == "system" else "user", "content": msg.content}
                                for msg in assessment_messages(plan, visible, previous)]
                    key = messages[-1]["content"]
                    if key not in assessment_cache:
                        start = monotonic()
                        try:
                            data = parse_assessment(await request(client, messages, max_tokens=8192))
                        except ValueError as exc:
                            data = exc
                        assessment_cache[key] = data, round((monotonic() - start) * 1000)
                    data, elapsed = assessment_cache[key]
                    stage_ms.append(elapsed)
                    if isinstance(data, ValueError):
                        raise data
                    return data

                rubric = rubrics[case.id]
                answer_cache = {}
                for variant in VARIANTS:
                    stage_ms.clear()
                    entry = target["variants"][variant] = {}
                    try:
                        result = await retrieve_evidence(plan, search, assess, variant=variant)
                        snippets = {row["chunk_id"]: row["snippet"] for row in result["evidence"]}
                        owners = {row["chunk_id"]: row["paper_id"] for row in result["evidence"]}
                        key = tuple(snippets.items())
                        if key not in answer_cache:
                            start = monotonic()
                            generated = await answer(client, case.query, list(snippets), snippets,
                                context_chars=FINAL_CHARS, per_chunk_chars=FINAL_CHARS, summary_chars=400)
                            answer_ms = round((monotonic() - start) * 1000)
                            generated.update(citation_coverage(generated, case, owners))
                            cited = {row["evidence_id"] for row in generated["citations"]} if generated.get("reference_valid") else set()
                            try:
                                grading = await grade(client, case.query, rubric["expected_answer"],
                                    generated, [row for row in result["evidence"] if row["chunk_id"] in cited])
                            except Exception as exc:
                                grading = {"error": type(exc).__name__}
                            answer_cache[key] = generated, answer_ms, grading
                        generated, answer_ms, grading = answer_cache[key]
                        visible_ids = set(generated["context"]["available_evidence_ids"])
                        entry.update(coverage=result["coverage"], trace=result["trace"], stop_reason=result["stop_reason"],
                            retrieval=score_case([row for row in result["evidence"] if row["chunk_id"] in visible_ids], case, TOP_K),
                            answer=generated, elapsed_ms=sum(stage_ms) + answer_ms)
                        if "error" in grading:
                            entry["error"] = grading["error"]
                        else:
                            entry["preliminary_grade"] = grading
                    except Exception as exc:
                        entry["error"] = type(exc).__name__
                    save()
                    print(f"{case.id} {variant} {entry.get('error') or (entry.get('preliminary_grade') or {}).get('verdict')}", flush=True)

                # Oracle runs are reported separately. Only a confirmed review
                # can provide labeled evidence, and only after the paired run.
                if rubric.get("decision") == "accepted" and any(
                    entry.get("preliminary_grade", {}).get("verdict") in {"partial", "fail"}
                    for entry in target["variants"].values()
                ):
                    async with session_scope() as session:
                        gold = {row.chunk_id: row for row in await session.scalars(
                            select(PaperChunk).where(PaperChunk.chunk_id.in_(case.evidence_ids)))}
                    snippets = {source["evidence_id"]: source["source_excerpt"] for source in rubric["sources"]
                                if source["evidence_id"] in gold and gold[source["evidence_id"]].paper_id == source["paper_id"]}
                    if len(snippets) == len(case.evidence_ids):
                        target["confirmed_evidence_answer"] = await answer(client, case.query, list(snippets), snippets,
                            context_chars=FINAL_CHARS, per_chunk_chars=FINAL_CHARS, summary_chars=400)
                    save()

        await asyncio.gather(*(evaluate(case, target) for case, target in zip(dataset.cases, report["cases"], strict=True)))
    report["status"] = "completed"
    save()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("review", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--concurrency", type=int, choices=range(1, 5), default=2)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a fresh output file")
    if not settings.crosspaper_evidence_enabled:
        parser.error("Enable CROSSPAPER_EVIDENCE_ENABLED for the isolated evaluation process")

    async def execute():
        try:
            await run(Dataset.model_validate_json(args.dataset.read_text(encoding="utf-8")),
                json.loads(args.review.read_text(encoding="utf-8")), args.output, concurrency=args.concurrency)
        finally:
            await close_db()

    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(execute())


if __name__ == "__main__":
    main()
