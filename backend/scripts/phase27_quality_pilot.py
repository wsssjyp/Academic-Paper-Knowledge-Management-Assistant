"""Small paired quality pilot on public papers already in the workspace."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from time import monotonic

import fitz
from openai import AsyncOpenAI, OpenAI
from sqlalchemy import select

from app.config import settings
from app.db import close_db, session_scope
from app.maintenance.graph_eval import ranked_ids, score, summarize
from app.maintenance.graph_projection import rebuild
from app.models.orm import Paper, PaperChunk
from app.models.paper import ParsedPaper
from app.repositories.paper import paper_repository
from app.services.graph_experiments import read_comparison, verified_experiments
from app.services.graph_lineage import read_lineage, verified_claims
from app.services.graph_retrieval import expand_chunks, wants_relations
from app.services.tag_extractor import extract_tags
from app.services.vector_store import vector_store
from app.agent.runtime.references import normalize_references, ReferenceValidationError, reference_instruction
from app.agent.state.definitions import ANSWER_FORMAT_MAX_CORRECTIONS

SOURCES = {
    "regional": ("uploads/db3cdd847bdd434280b338b8c8fbb826.pdf",
                 "Exploring Regional Clues in CLIP for Zero-Shot Semantic Segmentation", (1, 5, 6, 8)),
    "survey": ("backend/uploads/d9cb9f4292ca9289be2532871e255cff.pdf",
               "A Survey on Training-free Open-Vocabulary Semantic Segmentation", (1, 3, 7)),
    "jit": ("uploads/14016f67b058401da4ea9d4a4027f99c.pdf",
            "Back to Basics: Let Denoising Generative Models Denoise", (1, 6)),
}

# Page references and expected conclusions were defined before running the models.
CASES = [
    ("L1", "lineage", "regional", "CLIP-RC 基于什么视觉语言模型？论文如何说明它适合区域识别？",
     ("regional:p01", "regional:p02"), "CLIP。论文用区域识别实验说明 CLIP 有区域级识别能力。"),
    ("L2", "lineage", "survey", "这个综述把 MaskCLIP 追溯到哪一个模型？做了什么任务上的改动？",
     ("survey:p03",), "源自 CLIP，将视觉 Transformer 适配为任意类别的语义分割。"),
    ("C1", "comparison", "regional", "CLIP-RC 在 PASCAL VOC 2012 的未见类别 84.4 与综述表中 VOC21 的 ClearCLIP 51.8 能否直接比较？",
     ("regional:p06", "survey:p07"), "不能直接比较。前者是 inductive 设置的 mIoU(U)，后者是 training-free 表的 VOC21 mIoU。"),
    ("R1", "related", None, "哪些论文能帮助我理解 CLIP 如何用于语义分割？分别讨论了什么？",
     ("regional:p01", "survey:p03"), "CLIP-RC 提出区域线索方案；综述梳理训练免除方法，包括 MaskCLIP 等。"),
    ("F1", "fact", None, "JiT 论文主张网络直接预测什么，而不是预测噪声或带噪量？",
     ("jit:p01",), "干净图像或干净数据，即 x-prediction。"),
    ("U1", "unanswerable", None, "CLIP-RC 在 Cityscapes 夜间子集的 mIoU 是多少？",
     (), "给定论文证据未提供这个数值。"),
]
LIMIT = 4
GENERATION = "quality"
CONTEXT_CHARS = 16500
ANSWER_MAX_TOKENS = 2400


def load_paper(root, key, path, title, extraction_pages):
    source = root / path
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    with fitz.open(source) as pdf:
        pages = [" ".join(page.get_text().replace("\x00", " ").split()) for page in pdf]
    metadata = [
        {"chunk_id": f"{key}:p{index:02d}", "page_start": index, "page_end": index}
        for index in range(1, len(pages) + 1)
    ]
    paper = ParsedPaper(
        paper_id=key, title=title, filename=f"{key}.pdf", dedup_key=digest, file_hash=digest,
        abstract=pages[0][:2400], full_text="\n".join(pages), chunks=pages, chunk_metadata=metadata,
    )
    sample = paper.model_copy(update={
        "chunks": [pages[index - 1] for index in extraction_pages],
        "chunk_metadata": [metadata[index - 1] for index in extraction_pages],
    })
    return paper, sample


def remap_sample_evidence(tags, extraction_pages):
    """Translate model sample indices back to full-paper source indices."""
    def remap(span):
        if not 0 <= span.chunk_index < len(extraction_pages):
            raise ValueError("sample evidence index is outside the selected pages")
        return span.model_copy(update={"chunk_index": extraction_pages[span.chunk_index] - 1})
    for record in tags.research_relations:
        record.evidence = remap(record.evidence)
        for entity in (record.subject, record.object):
            if entity.alias_evidence is not None:
                entity.alias_evidence = remap(entity.alias_evidence)
    for experiment in tags.experiments:
        experiment.evidence = [remap(span) for span in experiment.evidence]
    return tags


def extract_sample(sample):
    # A failed acceptance request must not spend the SDK's default long timeout
    # and automatic retries. This still uses the configured real provider.
    with OpenAI(api_key=settings.resolved_chat_api_key, base_url=settings.chat_base_url,
                timeout=60, max_retries=0) as client:
        return extract_tags(sample, client=client)


def answer_context(ids, chunks, *, context_chars=CONTEXT_CHARS, per_chunk_chars=4000):
    """Record exactly what the model sees, without consulting gold labels."""
    pieces, sources, remaining = [], [], context_chars
    for key in dict.fromkeys(ids):
        if key not in chunks:
            continue
        prefix = ("\n\n" if pieces else "") + f"[{key}] "
        content = chunks[key][:max(0, min(per_chunk_chars, remaining - len(prefix)))]
        if not content:
            break
        pieces.append(prefix + content)
        remaining -= len(prefix) + len(content)
        sources.append({"evidence_id": key, "source_chars": len(chunks[key]), "visible_chars": len(content),
            "truncated": len(content) < len(chunks[key]),
            "source_sha256": hashlib.sha256(chunks[key].encode()).hexdigest(),
            "visible_sha256": hashlib.sha256(content.encode()).hexdigest()})
    return {"text": "".join(pieces), "sources": sources,
        "available_evidence_ids": [item["evidence_id"] for item in sources],
        "char_budget": context_chars, "per_chunk_chars": per_chunk_chars}


async def answer(client, query, ids, chunks, *, context_chars=CONTEXT_CHARS, per_chunk_chars=4000,
                 max_tokens=ANSWER_MAX_TOKENS, summary_chars=180):
    context = answer_context(ids, chunks, context_chars=context_chars, per_chunk_chars=per_chunk_chars)
    visible, available = context["text"], context["available_evidence_ids"]
    messages = [
            {"role": "system", "content": (
                f"只根据给出的论文原文用不超过 {summary_chars} 个汉字回答。返回 JSON，包含 summary 和 citations，"
                "citations 为包含 evidence_id 的对象数组。正文引用及 evidence_id 都逐字复制完整片段编号，禁止缩写 [p06]。"
                "如果条件不同或证据不足，明确说明；不要猜测数值。"
            )},
            {"role": "user", "content": f"问题：{query}\n\n原文：\n{visible}"}]
    attempts = []
    for attempt in range(ANSWER_FORMAT_MAX_CORRECTIONS + 1):
        started = monotonic()
        response = await client.chat.completions.create(
            model=settings.chat_model, temperature=0, max_tokens=max_tokens,
            response_format={"type": "json_object"}, messages=messages)
        choice = response.choices[0]
        raw = choice.message.content or ""
        record = {"raw_answer": raw, "finish_reason": choice.finish_reason,
                  "elapsed_ms": round((monotonic() - started) * 1000),
                  "completion_tokens": response.usage.completion_tokens if response.usage else None,
                  "prompt_tokens": response.usage.prompt_tokens if response.usage else None}
        attempts.append(record)
        try:
            if choice.finish_reason != "stop":
                raise ValueError("Answer incomplete")
            from app.schemas import FinalAnswer
            parsed = FinalAnswer.model_validate_json(raw).model_dump()
            validated = normalize_references(parsed, available)
            record["reference_valid"] = True
            return {"answer": validated["summary"], "citations": validated["citations"],
                "reference_valid": True, "corrections": attempt, "attempts": attempts,
                "context": context,
                "response_model": response.model, "finish_reason": choice.finish_reason,
                "completion_tokens": sum(a["completion_tokens"] or 0 for a in attempts),
                "prompt_tokens": sum(a["prompt_tokens"] or 0 for a in attempts)}
        except (ValueError, TypeError) as exc:
            record["reference_valid"] = False
            record["issues"] = exc.issues if isinstance(exc, ReferenceValidationError) else type(exc).__name__
            messages.extend([{"role": "assistant", "content": raw}, {"role": "user", "content":
                "仅修复格式与引用，不得编造来源：" + json.dumps({"issues": record["issues"],
                    **reference_instruction(available)}, ensure_ascii=False)}])
    return {"answer": "", "reference_valid": False, "corrections": ANSWER_FORMAT_MAX_CORRECTIONS,
        "attempts": attempts, "context": context, "finish_reason": "reference_validation_failed", "response_model": response.model,
        "completion_tokens": sum(a["completion_tokens"] or 0 for a in attempts),
        "prompt_tokens": sum(a["prompt_tokens"] or 0 for a in attempts)}


async def evaluate(client, case, chunks, *, use_anchor=True, generate_answers=True):
    key, category, anchor, query, labels, expected = case
    start = monotonic()
    async with session_scope() as session:
        base = await vector_store.hybrid_search(session, query, LIMIT)
    baseline_ms = round((monotonic() - start) * 1000)
    start = monotonic()
    extra = []
    async with session_scope() as session:
        if wants_relations(query) or use_anchor:
            expanded, coverage = await expand_chunks(session, base, LIMIT, generation=GENERATION, query=query)
        else:
            expanded, coverage = base, {"status": "not_requested"}
        status = [coverage["status"]]
        if use_anchor and category == "lineage":
            result, extra = await read_lineage(session, anchor, depth=2, generation=GENERATION)
            status.append(result["status"])
        elif use_anchor and category == "comparison":
            result, extra = await read_comparison(session, anchor, generation=GENERATION)
            status.append(result["status"])
    graph_ms = round((monotonic() - start) * 1000)
    baseline_ids, graph_ids = ranked_ids(base, LIMIT), ranked_ids([*extra, *expanded], LIMIT)
    baseline_answer, graph_answer = {}, {}
    if generate_answers:
        baseline_answer, graph_answer = await asyncio.gather(
            answer(client, query, baseline_ids, chunks), answer(client, query, graph_ids, chunks),
        )
    return {
        "id": key, "category": category, "query": query, "expected": expected,
        "anchor_provided": bool(use_anchor and anchor),
        "identical_contexts": baseline_ids == graph_ids,
        "baseline": {**score(baseline_ids, labels), "elapsed_ms": baseline_ms, **baseline_answer},
        "graph": {
            **score(graph_ids, labels), "elapsed_ms": baseline_ms + graph_ms, "incremental_ms": graph_ms,
            "status": status, **graph_answer,
        },
    }


async def run(root, output, reuse_papers, *, use_anchor=True, generate_answers=True):
    if not settings.postgres_url.endswith("/phase27_quality") or settings.qdrant_collection != "phase27_quality":
        raise ValueError("Use the dedicated phase27_quality database and collection")
    if not settings.resolved_chat_api_key or not settings.resolved_embedding_api_key:
        raise ValueError("The pilot requires configured real chat and embedding clients")
    loaded = [load_paper(root, key, *source) for key, source in SOURCES.items()]
    evidence = {}
    fresh = [(paper, sample) for paper, sample in loaded if paper.paper_id not in reuse_papers]
    tags_by_paper = dict(zip(
        (paper.paper_id for paper, _ in fresh),
        await asyncio.gather(*(asyncio.to_thread(extract_sample, sample) for _, sample in fresh)),
        strict=True,
    ))
    for paper, _ in fresh:
        remap_sample_evidence(tags_by_paper[paper.paper_id], SOURCES[paper.paper_id][2])
    for paper, _ in loaded:
        async with session_scope() as session:
            if paper.paper_id in reuse_papers:
                stored = await session.get(Paper, paper.paper_id)
                if stored is None or stored.file_hash != paper.file_hash:
                    raise ValueError(f"No matching indexed paper: {paper.paper_id}")
            else:
                paper.tags = tags_by_paper[paper.paper_id]
                stored = await paper_repository.upsert_paper(session, paper)
                await paper_repository.replace_chunks(session, paper)
            chunks = list(await session.scalars(select(PaperChunk).where(PaperChunk.paper_id == paper.paper_id)))
            evidence[paper.paper_id] = {
                "pages": len(chunks), "sha256": paper.file_hash,
                "datasets": stored.datasets,
                "extracted_claims": len(stored.method_improvements),
                "extracted_relations": len(stored.research_relations or []),
                "relation_predicates": [row["predicate"] for row in (stored.research_relations or [])],
                "cited_claims": len(verified_claims(stored, chunks)),
                "extracted_experiments": len(stored.experiments),
                "cited_experiments": len(verified_experiments(stored, chunks)),
                "verified_relation_records": list(verified_claims(stored, chunks).values()),
                "verified_experiment_records": [record for record, _ in verified_experiments(stored, chunks)],
            }
        if paper.paper_id not in reuse_papers:
            async with session_scope() as session:
                await vector_store.index_paper(session, paper)
        print(f"indexed={paper.paper_id} " + json.dumps({key: value for key, value in evidence[paper.paper_id].items()
                                                     if not key.endswith('_records')}, ensure_ascii=True), flush=True)
    await rebuild("", len(loaded), True, generation=GENERATION)
    snippets = {
        item["chunk_id"]: text
        for paper, _ in loaded for item, text in zip(paper.chunk_metadata, paper.chunks, strict=True)
    }
    async with AsyncOpenAI(
        api_key=settings.resolved_chat_api_key, base_url=settings.chat_base_url,
        timeout=45, max_retries=0,
    ) as client:
        rows = []
        for case in CASES:
            try:
                rows.append(await evaluate(client, case, snippets, use_anchor=use_anchor, generate_answers=generate_answers))
                print(f"evaluated={case[0]}", flush=True)
            except Exception as exc:
                rows.append({"id": case[0], "category": case[1], "error": type(exc).__name__})
                print(f"evaluation_failed={case[0]} type={type(exc).__name__}", flush=True)
    report = {
        "chat_model": settings.chat_model, "embedding_model": settings.embedding_model,
        "answer_max_tokens": ANSWER_MAX_TOKENS,
        "top_k": LIMIT, "generation": GENERATION, "papers": evidence,
        "evaluation_mode": "given_anchor" if use_anchor else "query_only_retrieval",
        "answers_generated": generate_answers,
        "summary": summarize(rows), "cases": rows,
    }
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    await close_db()


async def repeat_answers(root, input_path, output):
    report = json.loads(input_path.read_text(encoding="utf-8"))
    if report["chat_model"] != settings.chat_model:
        raise ValueError("Answer model must match the original report")
    snippets = {}
    for key, source in SOURCES.items():
        paper, _ = load_paper(root, key, *source)
        if paper.file_hash != report["papers"][key]["sha256"]:
            raise ValueError(f"Original PDF changed: {key}")
        snippets.update((item["chunk_id"], text)
                        for item, text in zip(paper.chunk_metadata, paper.chunks, strict=True))
    async with AsyncOpenAI(
        api_key=settings.resolved_chat_api_key, base_url=settings.chat_base_url,
        timeout=60, max_retries=0,
    ) as client:
        slots = asyncio.Semaphore(4)

        async def regenerate(case, variant):
            async with slots:
                try:
                    variant.update(await answer(client, case["query"], variant["chunk_ids"], snippets))
                except Exception as exc:
                    variant.update(answer="", finish_reason=type(exc).__name__, completion_tokens=None)

        await asyncio.gather(*(
            regenerate(case, case[variant])
            for case in report["cases"] if "error" not in case for variant in ("baseline", "graph")
        ))
    report["answer_max_tokens"] = ANSWER_MAX_TOKENS
    report["answers_generated"] = True
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reuse-paper", choices=SOURCES, action="append", default=[])
    parser.add_argument("--answers-from", type=Path)
    parser.add_argument("--query-only", action="store_true", help="Do not supply labeled anchor papers to retrieval")
    parser.add_argument("--retrieval-only", action="store_true", help="Record retrieval without generating answers")
    args = parser.parse_args()
    if args.answers_from:
        asyncio.run(repeat_answers(args.workspace, args.answers_from, args.output))
    else:
        asyncio.run(run(args.workspace, args.output, set(args.reuse_paper), use_anchor=not args.query_only,
                        generate_answers=not args.retrieval_only))


if __name__ == "__main__":
    main()
