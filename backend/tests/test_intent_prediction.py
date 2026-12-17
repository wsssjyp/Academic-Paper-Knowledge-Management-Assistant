"""Evaluation capture must isolate gold labels and never execute business tools."""
import importlib.util
import json
from pathlib import Path

from langchain_core.messages import AIMessage
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "predict_intent_router.py"
spec = importlib.util.spec_from_file_location("intent_prediction", SCRIPT)
prediction = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prediction)


def test_projection_excludes_labels_and_noninput_metadata():
    from app.agent.intent.router import build_input
    state = prediction.sample_state({"id": "sample", "text": "总结选中论文",
        "context": {"selected_paper_ids": ["p1"]},
        "expected": {"secret": "GOLD_LABEL_SENTINEL"}, "tags": ["TAG_SENTINEL"]})
    payload = build_input(state, char_budget=16000)
    encoded = json.dumps(payload)
    assert "GOLD_LABEL_SENTINEL" not in encoded and "TAG_SENTINEL" not in encoded
    assert "paper:p1" in payload["available_source_refs"]


@pytest.mark.asyncio
async def test_capture_saves_real_response_metadata_and_never_claims_execution(monkeypatch, tmp_path):
    from app.agent import llm
    class Model:
        async def ainvoke(self, messages):
            return AIMessage(content=json.dumps({"primary_intent": "answer_question", "confidence": .9,
                "tasks": [{"id": "t1", "intent": "answer_question", "slots": {}, "depends_on": []}]}),
                usage_metadata={"input_tokens": 12, "output_tokens": 8, "total_tokens": 20})
    monkeypatch.setattr(llm, "build_router_model", lambda name: Model())
    output = tmp_path / "predictions.jsonl"
    samples = [{"id": "rule", "text": "你好", "context": {}},
               {"id": "model", "text": "解释什么是对比学习", "context": {}}]
    await prediction.capture(samples, output, model_name="fake-model")
    rule, row = map(json.loads, output.read_text(encoding="utf-8").splitlines())
    assert rule["recognition_source"] == "rule" and rule["model"] is None
    assert rule["attempts"] == 0 and rule["usage"]["total_tokens"] == 0
    assert row["decision"]["primary_intent"] == "answer_question"
    assert row["recognition_source"] == "model"
    assert row["model"] == "fake-model" and row["usage"]["total_tokens"] == 20
    assert "execution_observation" not in row
    with pytest.raises(FileExistsError):
        await prediction.capture(samples, output)
