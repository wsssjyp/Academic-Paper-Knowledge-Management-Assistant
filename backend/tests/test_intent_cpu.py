import json

import pytest

from app.agent.intent.cpu import load_cpu_model, recognize_by_cpu, recognize_by_rule


@pytest.fixture
def artifact(tmp_path):
    data = {
        "version": 1, "vocabulary": {"关于": 0, "总结": 1, "什么": 2}, "idf": [1.0, 1.0, 1.0],
        "domains": {"labels": ["conversation", "research"], "weights": [[4.0, 4.0, -4.0]], "bias": [0.0]},
        "intents": {
            "conversation": {"labels": ["answer_question"], "weights": [], "bias": []},
            "research": {"labels": ["read_sources", "retrieve_sources"],
                         "weights": [[1.0, -4.0, 0.0]], "bias": [0.0]},
        },
    }
    path = tmp_path / "intent.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_cpu_classifies_domains_and_extracts_only_supported_slots(artifact):
    path = str(artifact)
    retrieval = recognize_by_cpu("帮我找关于 GraphRAG 的论文", {}, path)
    assert retrieval.required_roles == ["researcher"]
    assert retrieval.tasks[0].slots["query"] == "GraphRAG"
    reading = recognize_by_cpu("总结选中的材料", {"selected_material_ids": ["m1"]}, path)
    assert reading.tasks[0].slots["source_refs"] == ["material:m1"]
    question = recognize_by_cpu("什么是对比学习？", {}, path)
    assert question.primary_intent == "answer_question" and not question.required_roles


def test_read_rule_uses_only_the_selected_source_kind_and_needs_a_complete_match():
    options = {"selected_paper_ids": ["p1"], "selected_material_ids": ["m1"]}
    assert recognize_by_rule("总结选中的论文。", options).tasks[0].slots["source_refs"] == ["paper:p1"]
    assert recognize_by_rule("概括已选材料", options).tasks[0].slots["source_refs"] == ["material:m1"]
    assert recognize_by_rule("总结选中的论文", {"selected_material_ids": ["m1"]}) is None
    assert recognize_by_rule("总结选中的论文，然后写正文", options) is None


@pytest.mark.parametrize("text, options", [
    ("帮我找论文", {}),
    ("帮我找关于对比学习的论文，然后写摘要", {}),
    ("帮我找关于目标检测并帮我写一段摘要的论文", {}),
    ("不要搜索，帮我找关于对比学习的论文", {}),
    ("总结选中的材料", {"selected_paper_ids": ["p1"]}),
    ("总结选中的论文", {"selected_paper_ids": [f"p{i}" for i in range(31)]}),
    ("继续", {}),
    ("什么是" + "数据" * 100, {}),
])
def test_cpu_abstains_for_unclear_requests_or_incomplete_slots(artifact, text, options):
    assert recognize_by_cpu(text, options, str(artifact)) is None


def test_classifier_abstains_when_domain_is_uncertain_or_intents_tie(artifact):
    data = json.loads(artifact.read_text(encoding="utf-8"))
    data["domains"]["weights"] = [[0.0, 4.0, -4.0]]
    data["intents"]["research"]["weights"] = [[1.0, 0.0, 0.0]]
    artifact.write_text(json.dumps(data), encoding="utf-8")
    model = load_cpu_model(str(artifact))
    assert model.classify("帮我找关于异常检测的论文") is None
    assert model.classify("总结选中的论文") is None


def test_invalid_model_abstains(artifact):
    artifact.write_text('{"version": 0}', encoding="utf-8")
    assert recognize_by_cpu("什么是对比学习？", {}, str(artifact)) is None
