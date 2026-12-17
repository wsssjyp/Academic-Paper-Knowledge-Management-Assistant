import json

import pytest

from app.agent.intent.cpu import CpuIntentModel, _extract_slots, context_features, load_cpu_model, recognize_by_cpu, recognize_by_rule
from app.agent.intent.selected_sources import focused_source_slots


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


def test_read_rule_resolves_selected_project_materials():
    options = {"selected_paper_ids": ["p1"], "selected_material_ids": ["m1"]}
    decision = recognize_by_rule("请帮我总结当前已选的项目材料。", options)
    assert decision.primary_intent == "read_sources"
    assert decision.tasks[0].slots["source_refs"] == ["material:m1"]
    assert recognize_by_rule("总结选中的项目材料", {"selected_paper_ids": ["p1"]}) is None


@pytest.mark.parametrize("text, topic, count", [
    ("找三篇关于 GraphRAG 的论文", "GraphRAG", 3),
    ("查找关于时间序列检测的二十一篇论文", "时间序列检测", 21),
    ("检索３篇关于原型学习的文献", "原型学习", 3),
    ("Find twenty-one papers about Vision Transformers.", "Vision Transformers", 21),
    ("Find 1 paper on calibration", "calibration", 1),
])
def test_counted_retrieval_preserves_original_topic_and_count(text, topic, count):
    decision = recognize_by_rule(text, {})
    assert decision.primary_intent == "retrieve_sources" and decision.required_roles == ["researcher"]
    slots = decision.tasks[0].slots
    assert slots["query"] == topic and slots["output_requirements"]["count"] == count


def test_existing_unspecified_english_retrieval_remains_supported():
    assert _extract_slots("find some papers about GraphRAG", "retrieve_sources", {}) == {"query": "GraphRAG"}


@pytest.mark.parametrize("text", [
    "找关于GraphRAG的101篇论文", "找关于GraphRAG的1000篇论文", "找关于GraphRAG的两三篇论文",
    "找三篇关于GraphRAG并列出摘要的论文", "找三篇关于近五年GraphRAG的论文",
    "Find three papers about GraphRAG, then summarize them", "Find 0 papers about GraphRAG",
])
def test_incomplete_or_compound_counts_are_not_silently_discarded(artifact, text):
    assert recognize_by_rule(text, {}) is None
    assert recognize_by_cpu(text, {}, str(artifact)) is None


def test_compare_rule_uses_exactly_the_available_selected_papers():
    options = {"selected_paper_ids": ["p1", "p2"], "selected_material_ids": ["m1"]}
    decision = recognize_by_rule("比较已选两篇论文的方法。", options)
    assert decision.primary_intent == "analyze_sources" and decision.required_roles == ["researcher"]
    assert decision.tasks[0].slots == {"source_refs": ["paper:p1", "paper:p2"], "query": "方法"}
    english = recognize_by_rule("Compare the methods of the two selected papers.", options)
    assert english.tasks[0].slots == {"source_refs": ["paper:p1", "paper:p2"], "query": "methods"}
    assert recognize_by_rule("比较已选两篇论文的方法", {"selected_paper_ids": ["p1", "p2", "p3"]}) is None
    assert recognize_by_rule("比较选中的论文", {"selected_paper_ids": ["p1", "p1"]}) is None
    assert recognize_by_rule("比较已选论文的方法并设计实验", options) is None


def test_cpu_compares_polite_requests_after_domain_classification(tmp_path):
    path = tmp_path / "compare-model.json"
    path.write_text(json.dumps({
        "version": 1, "vocabulary": {"对比": 0}, "idf": [1.0],
        "domains": {"labels": ["conversation", "research"], "weights": [[4.0]], "bias": [0.0]},
        "intents": {
            "conversation": {"labels": ["answer_question"], "weights": [], "bias": []},
            "research": {"labels": ["analyze_sources", "retrieve_sources"], "weights": [[-4.0]], "bias": [0.0]},
        },
    }), encoding="utf-8")
    options = {"selected_paper_ids": ["p1", "p2"]}
    text = "请帮我对比选中文献的方法"
    assert recognize_by_rule(text, options) is None
    cpu = recognize_by_cpu(text, options, str(path))
    assert cpu.primary_intent == "analyze_sources"
    assert cpu.tasks[0].slots["source_refs"] == ["paper:p1", "paper:p2"]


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


def test_trained_fallback_label_is_not_emitted_as_a_task_intent(artifact):
    data = json.loads(artifact.read_text(encoding="utf-8"))
    data["domains"] = {"labels": ["conversation", "fallback"], "weights": [[0.0, 0.0, 4.0]], "bias": [0.0]}
    data["intents"].pop("research")
    data["intents"]["fallback"] = {"labels": ["fallback"], "weights": [], "bias": []}
    artifact.write_text(json.dumps(data), encoding="utf-8")
    text = "什么是对比学习？"
    assert load_cpu_model(str(artifact)).classify(text)[0] == "fallback"
    assert recognize_by_cpu(text, {}, str(artifact)) is None


def test_focused_source_slots_keep_original_request_and_bind_ui_selection():
    text = "Compare the chosen sources' data split rules and distinguish their preprocessing steps"
    assert focused_source_slots(text, "analyze_sources", {"selected_paper_ids": ["p1", "p2", "p2"]}) == {
        "query": text, "source_refs": ["paper:p1", "paper:p2"],
    }
    assert focused_source_slots(text, "read_sources", {"selected_paper_ids": ["p1", "p2"]}) is None


@pytest.mark.parametrize("text, intent, options", [
    ("Compare the selected sources' methods", "analyze_sources",
     {"selected_paper_ids": ["p1", "p2"], "selected_material_ids": ["m1"]}),
    ("Compare the two selected sources' protocols", "analyze_sources", {"selected_paper_ids": ["p1", "p2", "p3"]}),
    ("Summarize the selected project materials", "read_sources", {"selected_paper_ids": ["p1"]}),
    ("Summarize these results", "read_sources", {"selected_paper_ids": ["p1", "p2"]}),
    ("Summarize the selected articles, then draft the abstract opening", "read_sources",
     {"selected_paper_ids": ["p1", "p2"]}),
    ("比较选中文献的批处理策略，并设计一组验证方案", "analyze_sources", {"selected_paper_ids": ["p1", "p2"]}),
    ("比较上一轮选中的论文方法", "analyze_sources", {"selected_paper_ids": ["p1", "p2"]}),
])
def test_focused_source_slots_leave_ambiguous_or_compound_requests_for_fallback(text, intent, options):
    assert focused_source_slots(text, intent, options) is None


def test_context_artifact_uses_the_same_l0_signal_and_selection_features(artifact):
    options = {"selected_paper_ids": ["p1", "p1", "p2"], "selected_material_ids": []}
    assert context_features("Compare the chosen sources", options) == (
        "paper_count=2", "material_count=0", "l0=compare_prefix",
    )
    data = json.loads(artifact.read_text(encoding="utf-8"))
    data.update(version=2, context_columns=["paper_count=2"])
    data["domains"]["weights"] = [[0.0, 4.0, -4.0, 20.0]]
    data["intents"]["research"]["weights"] = [[4.0, -4.0, 0.0, 0.0]]
    model = CpuIntentModel.model_validate(data)
    assert model.classify("关于") is None
    assert model.classify("关于", options)[0] == "retrieve_sources"
    assert model.classify("", options) is None
