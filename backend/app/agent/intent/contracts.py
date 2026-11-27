"""Small action vocabulary, typed slots and deterministic plan requirements."""
from __future__ import annotations

import re
from typing import Any, Literal, ClassVar

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class OutputRequirements(StrictModel):
    language: str | None = Field(default=None, max_length=40)
    style: str | None = Field(default=None, max_length=100)
    length: str | None = Field(default=None, max_length=100)
    count: int | None = Field(default=None, ge=1, le=100)


class AnswerSlots(StrictModel):
    query: str | None = Field(default=None, max_length=2000)
    source_refs: list[str] = Field(default_factory=list, max_length=30)
    output_requirements: OutputRequirements | None = None


class SourceSlots(AnswerSlots):
    pass


class TargetRange(StrictModel):
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)

    @model_validator(mode="before")
    @classmethod
    def legacy_keys(cls, value):
        # Read old Router checkpoints, but always emit the workspace contract.
        if isinstance(value, dict) and set(value) == {"start", "end"}:
            return {"start_line": value["start"], "end_line": value["end"]}
        return value

    @model_validator(mode="after")
    def ordered(self):
        if self.end_line < self.start_line:
            raise ValueError("end_line must be greater than or equal to start_line")
        return self


class WritingSlots(SourceSlots):
    FORMAL: ClassVar[bool] = True
    target_path: str | None = Field(default=None, max_length=300)
    target_range: TargetRange | None = None
    entire_file: bool = False

    @model_validator(mode="after")
    def safe_target(self):
        if self.target_path:
            validate_path(self.target_path, formal=self.FORMAL)
        return self


class AnalysisSlots(WritingSlots):
    FORMAL: ClassVar[bool] = False


def validate_path(value: str, *, formal: bool) -> None:
    from fastapi import HTTPException
    from app.workspaces.service import safe_path
    try:
        safe_path(value, formal=formal)
    except HTTPException:
        raise ValueError("Invalid or unsupported relative workspace path") from None


class CompileSlots(StrictModel):
    target_path: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def safe_target(self):
        if self.target_path:
            validate_path(self.target_path, formal=True)
            if not self.target_path.lower().endswith(".tex"):
                raise ValueError("Compile target must be a LaTeX file")
        return self


# Each definition includes positive and negative examples so prompts and validation
# share one vocabulary. Research claims require a specialist; casual definitions do not.
CONTRACTS = {
    "answer_question": (AnswerSlots, None, "交流、概念解释、已审回复的简短表达调整；不含新的文献分析或正文修改"),
    "retrieve_sources": (SourceSlots, "researcher", "检索论文或材料；不含仅阅读已选来源"),
    "read_sources": (SourceSlots, "researcher", "阅读或总结指定来源；不含写新的论文正文"),
    "analyze_sources": (SourceSlots, "researcher", "基于来源比较文献的方法、设置或研究结论；不含普通术语解释，实验数据/排名解读另列 interpret_results"),
    "draft_text": (WritingSlots, "writer", "撰写新的论文内容；聊天中交候选无需文件路径"),
    "revise_text": (WritingSlots, "writer", "修改论文正文或候选稿；聊天措辞候选无需文件路径，不含把刚才普通回复说短一点"),
    "design_experiment": (SourceSlots, "experimenter", "设计实验方案；不执行实验代码"),
    "interpret_results": (SourceSlots, "experimenter", "解读实验数据、结果排名、误差或统计可信度；可以就有限观测谨慎分析，不能编造缺失数据或显著性"),
    "workspace_analyze": (AnalysisSlots, None, "需要工作区运行的离线分析；不含只读文献分析，不执行实验代码"),
    "compile_document": (CompileSlots, None, "编译草稿；省略路径可使用固定草稿的主文件"),
    "unsupported": (AnswerSlots, None, "超出系统能力，例如代跑训练或发送邮件；说明能力边界"),
}
IntentName = Literal["answer_question", "retrieve_sources", "read_sources", "analyze_sources",
                     "draft_text", "revise_text", "design_experiment", "interpret_results",
                     "workspace_analyze", "compile_document", "unsupported"]


class IntentTask(StrictModel):
    id: str = Field(min_length=1, max_length=60)
    intent: IntentName
    slots: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def typed_slots(self):
        self.slots = CONTRACTS[self.intent][0].model_validate(self.slots).model_dump(exclude_none=True)
        return self


class IntentConstraints(StrictModel):
    forbidden_actions: list[Literal["search", "write", "compile"]] = Field(default_factory=list, max_length=3)
    notes: list[str] = Field(default_factory=list, max_length=12)


class IntentQuestion(StrictModel):
    question: str = Field(min_length=1, max_length=500)
    suggestion: str = Field(default="", max_length=500)


class IntentDecision(StrictModel):
    schema_version: Literal["1"] = "1"
    primary_intent: Literal["answer_question", "retrieve_sources", "read_sources", "analyze_sources",
                            "draft_text", "revise_text", "design_experiment", "interpret_results",
                            "workspace_analyze", "compile_document", "unsupported", "composite"]
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)
    tasks: list[IntentTask] = Field(min_length=1, max_length=12)
    relation: Literal["new", "continue", "refine", "switch", "uncertain"] = "new"
    constraints: IntentConstraints = Field(default_factory=IntentConstraints)
    needs_clarification: bool = False
    missing_slots: list[str] = Field(default_factory=list, max_length=12)
    questions: list[IntentQuestion] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def coherent(self):
        seen = set()
        for task in self.tasks:
            if task.id in seen or not set(task.depends_on) <= seen:
                raise ValueError("Tasks must have unique IDs and dependencies on earlier tasks")
            seen.add(task.id)
        expected = self.tasks[0].intent if len(self.tasks) == 1 else "composite"
        if self.primary_intent != expected:
            raise ValueError("primary_intent must agree with tasks")
        if any(t.intent == "unsupported" for t in self.tasks) and len(self.tasks) != 1:
            raise ValueError("Unsupported requests cannot silently dispatch a supported subset")
        if self.questions or self.missing_slots:
            self.needs_clarification = True
        if self.needs_clarification and not self.questions:
            raise ValueError("Clarification requires specific questions")
        return self

    @property
    def required_roles(self) -> list[str]:
        roles = {CONTRACTS[task.intent][1] for task in self.tasks} - {None}
        return [role for role in ("researcher", "writer", "experimenter") if role in roles]

    @property
    def task_kind(self) -> str:
        roles = self.required_roles
        if len(roles) > 1:
            return "mixed"
        if roles:
            return {"researcher": "research", "writer": "writing", "experimenter": "experiment"}[roles[0]]
        return "execution" if any(t.intent in {"workspace_analyze", "compile_document"} for t in self.tasks) else "conversation"


def parse_model_decision(content: str) -> tuple[IntentDecision, list[dict]]:
    """Repair only a redundant primary label after strict task validation."""
    import json
    from pydantic import ValidationError

    try:
        return IntentDecision.model_validate_json(content), []
    except ValidationError as original:
        errors = original.errors(include_url=False, include_context=False)
        if len(errors) != 1 or errors[0]["loc"] != () or errors[0]["msg"] != "Value error, primary_intent must agree with tasks":
            raise
        payload = json.loads(content)
        primary = payload["primary_intent"]
        intents = [task["intent"] for task in payload["tasks"]]
        # Contradictory classifications and unsupported requests remain errors.
        if "unsupported" in intents or primary == "unsupported" or (primary not in intents and primary != "composite"):
            raise
        expected = intents[0] if len(intents) == 1 else "composite"
        payload["primary_intent"] = expected
        decision = IntentDecision.model_validate(payload)
        return decision, [{"field": "primary_intent", "original": primary,
                           "normalized": expected, "reason": "derived_from_validated_tasks"}]


SEARCH_TOOLS = frozenset({"paper_search", "search_chunks", "external_paper_search", "list_papers",
                          "postgres_graph_query", "file_search", "context_search", "memory_search",
                          "collect_paper_evidence"})
WRITE_TOOLS = frozenset({"file_write", "sandbox_write_file", "workspace_write_candidate", "save_reviewed_candidate",
                         "paper_relation_create", "memory_suggest"})
COMPILE_TOOLS = frozenset({"workspace_compile"})


def restrict_tools(names: set[str], constraints: dict | None) -> set[str]:
    forbidden = set((constraints or {}).get("forbidden_actions", []))
    blocked = set()
    for action, tools in (("search", SEARCH_TOOLS), ("write", WRITE_TOOLS), ("compile", COMPILE_TOOLS)):
        if action in forbidden:
            blocked |= tools
    # Arbitrary shell commands could bypass any of these restrictions.
    if forbidden:
        blocked.add("sandbox_execute")
    return names - blocked


def explicit_restrictions(text: str) -> set[str]:
    """Only restrictive fast rules; they can never identify or authorize an action."""
    patterns = {
        "search": r"(?:不要|别|禁止|无需|不需要|不得|不准|不允许)(?:再|进行|任何|额外|自动)*\s*(?:搜索|检索|查找)|\b(?:do not|don't|no)\s+(?:search|retrieve)\b",
        "write": r"(?:不要|别|禁止|不得)\s*(?:再|自动)?(?:修改|写入|写|保存)(?:任何)?(?:文件|正文|草稿)|\b(?:do not|don't)\s+(?:write|modify|save)\s+(?:any\s+)?files?\b",
        "compile": r"(?:不要|别|禁止|无需|不需要|不得|不准|不允许)\s*(?:再|自动)?编译|\b(?:do not|don't|no)\s+compil(?:e|ation)\b",
    }
    return {key for key, pattern in patterns.items() if re.search(pattern, text, re.I)}


def validate_plan(plan: dict, decision: dict | None) -> None:
    if not decision:
        return
    recognized = IntentDecision.model_validate(decision)
    if recognized.needs_clarification:
        raise PermissionError("Intent clarification must be completed before planning")
    if not set(recognized.required_roles) <= set(plan.get("required_roles", [])):
        raise PermissionError("Plan cannot omit Router-required specialist roles")
    if recognized.required_roles and plan.get("task_kind") in {"conversation", "execution"}:
        raise PermissionError("Professional intent cannot be downgraded to conversation/execution")
