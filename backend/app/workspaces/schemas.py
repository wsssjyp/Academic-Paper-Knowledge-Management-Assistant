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

class DraftSave(BaseModel):
    base_revision: int = Field(ge=0)
    files: dict[str, str]
    main_file: str | None = None
    assets: dict[str, dict] | None = None
    candidate_ids: list[str] | None = None

class DraftAction(BaseModel):
    base_revision: int = Field(ge=0)

class DraftAccept(DraftAction):
    base_version_id: str

class DraftMerge(DraftAction):
    candidate_id: str

class ImportConfirm(DraftAction):
    main_file: str | None = None
    overwrite: bool = False
    replace_defaults: bool = False
