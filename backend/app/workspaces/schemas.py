from pydantic import BaseModel, Field

class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)

class FileEdit(BaseModel):
    path: str = Field(max_length=300)
    content: str = Field(max_length=2_000_000)
    base_version_id: str

class CandidateCreate(FileEdit):
    missing_facts: list[str] = Field(default_factory=list, max_length=200)
    source_ids: list[str] = Field(default_factory=list, max_length=200)

class SourceCreate(BaseModel):
    paper_id: str
    page_start: int | None = Field(default=None, ge=1)
    page_end: int | None = Field(default=None, ge=1)
    location: str | None = Field(default=None, max_length=1000)

class RestoreRequest(BaseModel):
    base_version_id: str
