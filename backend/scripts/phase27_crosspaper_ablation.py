"""Measure the four retrieval arms and three latency ablations on an isolated corpus."""

import argparse
import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
from time import monotonic

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from openai import AsyncOpenAI
from sqlalchemy import select

from app.agent.subagents.crosspaper import assessment_messages, assessment_usage, numbered_view, parse_assessment
from app.agent.tools.capabilities import ToolContext
from app.config import settings
from app.db import close_db, session_scope
from app.maintenance.graph_eval import Dataset, score_case, validate_corpus, verify_review_sources
from app.mcp_tools.arguments import ChunkSearchArgs
from app.mcp_tools.business import _search_chunks
from app.models.orm import Paper
from app.services.crosspaper_evidence import (
    EvidencePlan, EXCERPT_V2, FINAL_CHARS, INCREMENTAL_STRATEGIES, INCREMENTAL_V2, LEGACY_STRATEGY,
    NUMBERED_STRATEGIES, PARALLEL_STRATEGY, TOP_K, QueryFailed, retrieve_evidence,
)
from app.services.graph_generation import active_generation
from app.services.graph_retrieval import SEARCHABLE_STATUSES
from scripts.phase27_crosspaper_answers import citation_coverage
from scripts.phase27_quality_pilot import answer

ARMS = {
    **{variant: (variant, LEGACY_STRATEGY) for variant in ("baseline", "selection", "followup", "combined")},
    "parallel": ("combined", PARALLEL_STRATEGY),
    "excerpts": ("combined", EXCERPT_V2),
    "incremental": ("combined", INCREMENTAL_V2),
}


async def request(client, messages, *, max_tokens=4096, telemetry=None):
    started = monotonic()
    response = await client.chat.completions.create(model=settings.chat_model, temperature=0,
        max_tokens=max_tokens, response_format={"type": "json_object"}, messages=messages)
    choice = response.choices[0]
    if telemetry is not None:
        metadata = {"token_usage": response.usage.model_dump()} if response.usage else {}
        transcript = [(SystemMessage if item["role"] == "system" else HumanMessage)(content=item["content"])
                      for item in messages]
        telemetry.update(assessment_usage(AIMessage(content=choice.message.content or "", response_metadata=metadata),
            transcript, elapsed_ms=(monotonic() - started) * 1000))
    if choice.finish_reason != "stop" or not choice.message.content:
        raise ValueError("Incomplete evaluation model reply")
    return choice.message.content


async def requirements(client, question, catalog):
    content = await request(client, [
        {"role": "system", "content": (
            "把问题拆成需要原文支持的事实。只使用问题和现有论文元数据。用可能出现在原文中的英文检索词。"
            "优先保留 2 到 4 个核心事实。同一段原文支持的事实可复用查询。"
            "查询包含所问字段的具体术语（例如训练迭代数用 training schedule、iterations、training split）。"
            "训练配置是一项事实，明确查论文报告的实验数据集和实际配置数值；定义取原文判据。"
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


def summarize(rows, arms=ARMS):
    summary = {}
    for variant in arms:
        data = [row["variants"][variant] for row in rows if variant in row["variants"]]
        scored = [row for row in data if "retrieval" in row]
        recalls = [row["retrieval"]["recall"] for row in scored if row["retrieval"]["recall"] is not None]
        grading = [row["preliminary_grade"] for row in data if "preliminary_grade" in row]
        times = sorted(row["elapsed_ms"] for row in data if "elapsed_ms" in row)
        summary[variant] = {"cases": len(rows), "errors": len(rows) - len(grading),
            "all_required_papers": sum(row["retrieval"].get("all_required_papers_retrieved", False) for row in scored),
            "complete_gold_evidence": sum(row["retrieval"]["recall"] == 1 for row in scored),
            "mean_gold_recall_at_4": sum(recalls) / len(recalls) if recalls else None,
            "results": {key: sum(row["verdict"] == key for row in grading) for key in ("pass", "partial", "fail")},
            "misattributions": sum(row["misattributions"] or 0 for row in grading),
            "search_calls": sum(len(row["trace"]["queries"]) for row in scored),
            "assessment_calls": sum(row["trace"]["model_calls"] for row in scored),
            "answer_calls": sum(len(row.get("answer", {}).get("attempts", [])) for row in data),
            "format_repair_calls": sum(max(0, len(row.get("answer", {}).get("attempts", [])) - 1) for row in data),
            "dense_query_attempts": sum(call.get("dense_query_attempts", 0) for row in scored for call in row["trace"]["queries"]),
            "rerank_requests": sum((call.get("rerank") or {}).get("status") in {"applied", "degraded"}
                                   for row in scored for call in row["trace"]["queries"]),
            "mean_ms": sum(times) / len(times) if times else None,
            "p95_ms": times[math.ceil(len(times) * .95) - 1] if times else None}
    return summary


def validate_suite(dataset, review, suite):
    digest = hashlib.sha256(dataset.model_dump_json().encode()).hexdigest()
    if review["dataset_sha256"] != digest:
        raise ValueError("Review and dataset fingerprints differ")
    if suite == "held-out":
        counts = {category: sum(case.category == category for case in dataset.cases)
                  for category in ("fact", "comparison", "lineage", "unanswerable")}
        if len(dataset.cases) != 12 or any(count != 3 for count in counts.values()):
            raise ValueError("Held-out evaluation needs three cases in each of the four categories")
        if (review.get("status") != "approved" or review.get("held_out") is not True
                or not review.get("reviewer_id") or not review.get("author_id")
                or review["reviewer_id"] == review["author_id"]
                or any(row.get("decision") != "accepted" for row in review["cases"])):
            raise ValueError("Held-out cases require independently approved sources and scoring rubrics")
        if set(review.get("evidence_sha256", {})) != {key for case in dataset.cases for key in case.evidence_ids}:
            raise ValueError("Held-out review must freeze every labeled source")
    rubrics = {row["case_id"]: row for row in review["cases"]}
    if (len(rubrics) != len(review["cases"]) or set(rubrics) != {case.id for case in dataset.cases}
            or not all(row.get("expected_answer") for row in rubrics.values())):
        raise ValueError("Every case needs a scoring rubric")
    return digest, rubrics


def arm_order(arms, offset):
    shift = offset % len(arms)
    return [*arms[shift:], *arms[:shift]]


async def run(dataset, review, output, *, concurrency=1, repeats=3, suite="development", arms=tuple(ARMS), case_ids=None):
    if not settings.postgres_url.endswith("/phase27_quality") or settings.qdrant_collection != "phase27_quality":
        raise ValueError("Use the dedicated phase27_quality database and collection")
    digest, rubrics = validate_suite(dataset, review, suite)
    await validate_corpus(dataset)
    await verify_review_sources(review)
    cases = [case for case in dataset.cases if not case_ids or case.id in case_ids]
    if case_ids and {case.id for case in cases} != set(case_ids):
        raise ValueError("Unknown case ID")
    async with session_scope() as session:
        columns = await session.execute(select(Paper.paper_id, Paper.title, Paper.abstract)
            .where(Paper.status.in_(SEARCHABLE_STATUSES)).order_by(Paper.paper_id))
        catalog = [{"paper_id": pid, "title": title, "abstract": (abstract or "")[:600]}
                   for pid, title, abstract in columns]
        generation = await active_generation(session)
    rows = [{"id": case.id, "repeat": repeat + 1, "variants": {},
             "order": arm_order(arms, index + repeat)}
            for repeat in range(repeats) for index, case in enumerate(cases)]
    report = {"status": "running", "timing_version": 2, "suite": suite, "dataset_sha256": digest,
        "generation": generation, "arms": {arm: ARMS[arm] for arm in arms},
        "repeats": repeats, "case_concurrency": concurrency, "replay_cache": False,
        "top_k": TOP_K, "context_chars": FINAL_CHARS, "retrieval_mode": settings.retrieval_mode,
        "rerank": {"enabled": settings.rerank_enabled, "model": settings.rerank_model,
                   "candidate_limit": settings.rerank_candidate_limit},
        "chat_model": settings.chat_model, "grading": "model_preliminary_pending_independent_review",
        "p95_basis": "per-arm wall time from first retrieval to final generated answer; excludes paired planning and grading",
        "cases": rows}

    def save():
        report["summary"] = summarize(rows, arms)
        report["by_repeat"] = {repeat: summarize([row for row in rows if row["repeat"] == repeat], arms)
                               for repeat in range(1, repeats + 1)}
        pending = output.with_suffix(output.suffix + ".tmp")
        pending.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(output)

    save()
    slots = asyncio.Semaphore(concurrency)
    async with AsyncOpenAI(api_key=settings.resolved_chat_api_key, base_url=settings.chat_base_url,
                           timeout=55, max_retries=0) as client:
        async def evaluate(case, target):
            async with slots:
                started = monotonic()
                try:
                    plan = await requirements(client, case.query, catalog)
                    target["plan"] = plan.model_dump()
                except Exception as exc:
                    target["plan_error"] = type(exc).__name__
                finally:
                    target["planning_ms"] = round((monotonic() - started) * 1000)
                    target["planning_calls"] = 1
                if "plan_error" in target:
                    save()
                    return

                async def search(*, query, paper_id, bridge, index):
                    try:
                        async with asyncio.timeout(30):
                            return await _search_chunks(ChunkSearchArgs(query=query, paper_id=paper_id, k=TOP_K,
                                candidate_pool=True, bridge=bridge), ToolContext(research_graph_generation=generation))
                    except TimeoutError as exc:
                        raise QueryFailed("timeout") from exc

                for arm in target["order"]:
                    variant, strategy = ARMS[arm]
                    numbered = strategy in NUMBERED_STRATEGIES
                    assessor_usage = []

                    async def assess(plan, visible, previous):
                        messages = [{"role": "system" if msg.type == "system" else "user", "content": msg.content}
                            for msg in assessment_messages(plan, visible, previous, numbered=numbered,
                                incremental=strategy in INCREMENTAL_STRATEGIES and bool(previous))]
                        usage = {"cache_hit": False, "calls": 1}
                        assessor_usage.append(usage)
                        refs, coverage = numbered_view(visible, previous) if numbered else (None, ())
                        content = await request(client, messages, max_tokens=8192, telemetry=usage)
                        return parse_assessment(content, references=refs, previous=coverage)

                    began = monotonic()
                    entry = target["variants"][arm] = {}
                    try:
                        result = await retrieve_evidence(plan, search, assess, variant=variant, strategy=strategy,
                                                         diagnostics=True)
                        for timing, usage in zip(result["trace"]["assessments"], assessor_usage, strict=True):
                            timing.update(usage)
                        entry.update(coverage=result["coverage"], trace=result["trace"], stop_reason=result["stop_reason"])
                        snippets = {row["chunk_id"]: row["snippet"] for row in result["evidence"]}
                        owners = {row["chunk_id"]: row["paper_id"] for row in result["evidence"]}
                        started = monotonic()
                        generated = await answer(client, case.query, list(snippets), snippets,
                            context_chars=FINAL_CHARS, per_chunk_chars=FINAL_CHARS, summary_chars=400)
                        entry["answer_ms"] = round((monotonic() - started) * 1000)
                        entry["elapsed_ms"] = round((monotonic() - began) * 1000)
                        generated.update(citation_coverage(generated, case, owners))
                        visible_ids = set(generated["context"]["available_evidence_ids"])
                        entry.update(retrieval=score_case([row for row in result["evidence"]
                            if row["chunk_id"] in visible_ids], case, TOP_K), answer=generated)
                        cited = {row["evidence_id"] for row in generated["citations"]} if generated.get("reference_valid") else set()
                        sources = [row for row in result["evidence"] if row["chunk_id"] in cited]
                        entry["preliminary_grade"] = await grade(client, case.query,
                            rubrics[case.id]["expected_answer"], generated, sources)
                    except Exception as exc:
                        entry["error"] = type(exc).__name__
                    save()
                    verdict = entry.get("error") or (entry.get("preliminary_grade") or {}).get("verdict")
                    print(f"{case.id} repeat={target['repeat']} {arm} {verdict}", flush=True)

        await asyncio.gather(*(evaluate(case, target) for target, case in zip(rows, cases * repeats, strict=True)))
    report["status"] = "completed"
    save()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("review", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--concurrency", type=int, choices=range(1, 5), default=1)
    parser.add_argument("--repeats", type=int, choices=range(1, 4), default=3)
    parser.add_argument("--suite", choices=("development", "held-out"), default="development")
    parser.add_argument("--arm", action="append", choices=tuple(ARMS))
    parser.add_argument("--case", action="append", dest="case_ids")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a fresh output file")
    if not settings.crosspaper_evidence_enabled:
        parser.error("Enable CROSSPAPER_EVIDENCE_ENABLED for the isolated evaluation process")

    async def execute():
        try:
            await run(Dataset.model_validate_json(args.dataset.read_text(encoding="utf-8")),
                json.loads(args.review.read_text(encoding="utf-8")), args.output, concurrency=args.concurrency, repeats=args.repeats,
                suite=args.suite, arms=tuple(dict.fromkeys(args.arm or ARMS)), case_ids=args.case_ids)
        finally:
            await close_db()

    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(execute())


if __name__ == "__main__":
    main()
