"""Postgres + Qdrant recommendation workflow for v2."""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from app.models.recommendation import (
    RecommendationReport,
    RecommendationSource,
    SuggestedExperiment,
)
from app.prompts.recommendation import RECOMMENDATION_SYSTEM
from app.v2.agent.llm import UnavailableChatModel, build_chat_model
from app.v2.db import session_scope
from app.v2.repositories.paper import paper_repository, paper_to_dict
from app.v2.services.vector_store import vector_store_v2

logger = logging.getLogger(__name__)


class RecommendationService:
    async def retrieve(self, query: str, top_k: int) -> list[RecommendationSource]:
        async with session_scope() as session:
            results = await vector_store_v2.hybrid_search(session, query, top_k)
            sources: list[RecommendationSource] = []
            for result in results:
                paper_id = str(result.get("paper_id", ""))
                paper = await paper_repository.get(session, paper_id)
                graph = await paper_repository.graph_subgraph(
                    session,
                    paper_id,
                    depth=2,
                )
                item = paper_to_dict(paper) if paper else result
                sources.append(
                    RecommendationSource(
                        paper_id=paper_id,
                        title=str(item.get("title", "")),
                        abstract=str(item.get("abstract", ""))[:2000],
                        rank=int(result.get("rank", 0)),
                        score=float(result.get("score", 0.0)),
                        graph_context_available=bool(graph.get("edges")),
                        retrieval_context={
                            "source": "qdrant-hybrid",
                            "tags": item.get("tags", {}),
                        },
                        context=graph,
                    )
                )
        return sources

    async def generate(
        self,
        query: str,
        sources: list[RecommendationSource],
        memory: dict[str, Any] | None = None,
    ) -> RecommendationReport:
        if not sources:
            raise ValueError("recommendation generation requires sources")
        model = build_chat_model()
        if isinstance(model, UnavailableChatModel):
            return self._fallback_report(query, sources)
        try:
            structured = model.with_structured_output(RecommendationReport)
            result = await structured.ainvoke(
                [
                    SystemMessage(content=RECOMMENDATION_SYSTEM),
                    HumanMessage(
                        content=json.dumps(
                            {
                                "query": query,
                                "memory": memory or {},
                                "sources": [
                                    source.model_dump()
                                    for source in sources
                                ],
                            },
                            ensure_ascii=False,
                        )
                    ),
                ]
            )
            if isinstance(result, RecommendationReport):
                return result
            return RecommendationReport.model_validate(result)
        except Exception:
            logger.exception("structured recommendation generation failed")
            return self._fallback_report(query, sources)

    @staticmethod
    def _fallback_report(
        query: str,
        sources: list[RecommendationSource],
    ) -> RecommendationReport:
        experiments = [
            SuggestedExperiment(
                title=f"围绕 {source.title[:80]} 的可复现实验",
                objective=f"验证与“{query}”相关的方法在受控设置下的表现。",
                rationale=(
                    "该建议由已检索论文的来源、标签和图谱上下文生成；"
                    "当前未配置聊天模型，因此作为证据充分度受限的候选方案。"
                ),
                related_papers=[source.paper_id],
                methods=[
                    str(item)
                    for item in source.retrieval_context.get("tags", {}).get(
                        "proposed_methods",
                        [],
                    )[:3]
                ],
                datasets=[
                    str(item)
                    for item in source.retrieval_context.get("tags", {}).get(
                        "datasets",
                        [],
                    )[:3]
                ],
                evaluation="先建立可比基线，再报告稳定性、成本和失败案例。",
            )
            for source in sources[:5]
        ]
        return RecommendationReport(
            summary=f"从 {len(sources)} 篇来源中整理了 {len(experiments)} 条候选实验。",
            experiments=experiments,
            risks=["未配置聊天模型，建议内容仅基于检索元数据。"],
            next_steps=["配置 CHAT_API_KEY 后重新生成完整结构化报告。"],
        )


recommendation_service = RecommendationService()

