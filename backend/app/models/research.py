"""Source-bound research records; model output never chooses persistent IDs."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RelationType = Literal["BASED_ON", "USES_COMPONENT", "ADAPTS", "IMPROVES_ON", "COMPARES_WITH"]
ExperimentField = Literal[
    "method", "dataset", "metric", "value", "task", "dataset_version", "split", "unit",
    "protocol", "backbone", "extra_training_data", "input_resolution",
]


class SourceSpan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quote: str = Field(min_length=8, max_length=2000)
    chunk_index: int = Field(ge=0)
    source_revision: str | None = Field(default=None, max_length=160)
    content_hash: str = Field(default="", max_length=64)


class ResearchEntity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=200)
    mention: str = Field(min_length=2, max_length=200)
    version: str = Field(default="", max_length=100)
    aliases: list[str] = Field(default_factory=list, max_length=8)
    alias_evidence: SourceSpan | None = None


class ResearchRelation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    predicate: RelationType
    subject: ResearchEntity
    object: ResearchEntity
    evidence: SourceSpan
    # A source assertion, never a claim that the system proved superiority.
    conditions: str = Field(default="", max_length=1000)


class ExperimentEvidence(SourceSpan):
    fields: list[ExperimentField] = Field(min_length=1, max_length=12)
