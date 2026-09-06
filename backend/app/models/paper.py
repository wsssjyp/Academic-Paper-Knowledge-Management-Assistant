"""Pydantic data models for papers and tags."""

from typing import Optional

from pydantic import BaseModel, Field


class TagSet(BaseModel):
    """Structured tags extracted from a paper by LLM."""

    directions: list[str] = Field(default_factory=list)
    proposed_methods: list[str] = Field(default_factory=list)
    compared_methods: list[str] = Field(default_factory=list)
    datasets: list[str] = Field(default_factory=list)
    innovations: list[str] = Field(default_factory=list)
    results: list[dict] = Field(default_factory=list)
    method_improvements: list[dict] = Field(default_factory=list)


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
    dedup_key: str = ""
    file_hash: str = ""
    tags: Optional[TagSet] = None
