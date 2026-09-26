"""Pydantic data models for papers and tags."""

from typing import Optional

from pydantic import BaseModel, Field, model_validator


def format_result_summary(result: dict) -> str:
    """Format a legacy result object as a readable Paper property string."""
    dataset = _clean_string(result.get("dataset"))
    metric = _clean_string(result.get("metric_name")) or _clean_string(
        result.get("metric")
    )
    value = _clean_string(result.get("value"))
    parts = [part for part in (dataset, metric, value) if part]
    return " | ".join(parts)


def _clean_string(value: object) -> str:
    """Return a stripped string or an empty value for nullable/non-string data."""
    return value.strip() if isinstance(value, str) else ""


class TagSet(BaseModel):
    """Structured tags extracted from a paper by LLM."""

    directions: list[str] = Field(default_factory=list)
    proposed_methods: list[str] = Field(default_factory=list)
    compared_methods: list[str] = Field(default_factory=list)
    datasets: list[str] = Field(default_factory=list)
    innovations: list[str] = Field(default_factory=list)
    result_summaries: list[str] = Field(default_factory=list)
    raw_keywords: list[str] = Field(default_factory=list)
    # Kept for compatibility with previously extracted tag payloads.
    results: list[dict] = Field(default_factory=list)
    method_improvements: list[dict] = Field(default_factory=list)

    @model_validator(mode="after")
    def populate_result_summaries(self) -> "TagSet":
        """Derive readable summaries from legacy results when needed."""
        if self.result_summaries or not self.results:
            return self
        self.result_summaries = [
            summary
            for summary in (
                format_result_summary(result)
                for result in self.results
                if isinstance(result, dict)
            )
            if summary
        ]
        return self


class ParsedPaper(BaseModel):
    """Structured output of the PDF parser."""

    paper_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    year: Optional[int] = None
    abstract: str = ""
    arxiv_id: Optional[str] = None
    filename: str
    full_text: str = ""
    chunks: list[str] = Field(default_factory=list)
    chunk_metadata: list[dict] = Field(default_factory=list)
    dedup_key: str = ""
    file_hash: str = ""
    tags: Optional[TagSet] = None
