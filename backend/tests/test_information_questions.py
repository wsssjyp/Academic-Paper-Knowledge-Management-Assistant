"""Structured public questions preserve legacy interrupts without granting scope."""
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from app.agent.tools import internal
from app.agent.tools.capabilities import ToolContext


@pytest.mark.asyncio
async def test_questions_and_suggestions_reach_interrupt_and_answers_return(monkeypatch):
    pause = Mock(return_value="问题：入口文件？\n回答：main.tex")
    monkeypatch.setattr(internal, "interrupt", pause)
    args = internal.InformationRequestArgs(questions=[{
        "question": "入口文件？", "suggestion": "main.tex"}])
    result = await internal._request_additional_info(args, ToolContext(run_id="r"))
    assert pause.call_args.args[0]["questions"] == [{"question": "入口文件？", "suggestion": "main.tex"}]
    assert result == {"information": "问题：入口文件？\n回答：main.tex"}
    assert "approved" not in result


def test_legacy_question_and_bounded_structured_questions():
    assert internal.InformationRequestArgs(question="数据集？").questions == []
    for value in ({}, {"question": "  "}, {"questions": [{"question": ""}]},
                  {"questions": [{"question": "x"}] * 7}):
        with pytest.raises(ValidationError):
            internal.InformationRequestArgs(**value)
