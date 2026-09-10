import json
from types import SimpleNamespace

from app.models.recommendation import RecommendationSource
from app.prompts.recommendation import RECOMMENDATION_SYSTEM
from app.services.recommendation_agent import (
    _build_prompt,
    generate_recommendations,
)


def make_source():
    return RecommendationSource(
        paper_id="1706.03762",
        title="Attention Is All You Need",
        rank=1,
        score=0.032,
        context={
            "paper": {"paper_id": "1706.03762"},
            "edges": [
                {
                    "type": "PROPOSES",
                    "source": {"paper_id": "1706.03762"},
                    "target": {"name": "Transformer"},
                }
            ],
            "nodes": [{"name": "Transformer"}],
        },
    )


def test_build_prompt_contains_query_graph_context_and_schema() -> None:
    source = make_source()

    prompt = _build_prompt("高效序列建模", [source])

    assert "高效序列建模" in prompt
    assert "1706.03762" in prompt
    assert "Transformer" in prompt
    assert '"experiments"' in prompt
    assert "Respond in simplified Chinese" in RECOMMENDATION_SYSTEM


def test_generate_recommendations_validates_model_response() -> None:
    report_json = {
        "summary": "基于 Transformer 相关论文提出实验方向。",
        "experiments": [
            {
                "title": "自注意力效率实验",
                "objective": "验证注意力计算效率。",
                "rationale": "来源论文提出 Transformer。",
                "related_papers": ["1706.03762"],
                "methods": ["Transformer"],
                "datasets": ["WMT14"],
                "evaluation": "对比 BLEU 和推理延迟。",
            }
        ],
        "risks": ["计算资源不足。"],
        "next_steps": ["先复现基线。"],
    }
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=json.dumps(report_json, ensure_ascii=False))
            )
        ]
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_: response))
    )

    report = generate_recommendations("高效序列建模", [make_source()], client=client)

    assert report.summary == report_json["summary"]
    assert report.experiments[0].title == "自注意力效率实验"
    assert report.experiments[0].related_papers == ["1706.03762"]
    assert report.risks == ["计算资源不足。"]
    assert report.next_steps == ["先复现基线。"]
