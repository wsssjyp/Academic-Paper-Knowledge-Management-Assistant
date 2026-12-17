from pydantic import BaseModel, ConfigDict, Field

class StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

class SearchArgs(StrictArgs):
    query: str = Field(min_length=1, max_length=2000)
    k: int = Field(default=8, ge=1, le=30)
    metadata_only: bool = False


class PaperIdArgs(StrictArgs):
    paper_id: str = Field(min_length=1, max_length=300)


class EmptyArgs(StrictArgs):
    pass


class GraphQueryArgs(StrictArgs):
    paper_id: str = Field(min_length=1, max_length=300)
    depth: int = Field(default=2, ge=1, le=3)
    compare_experiments: bool = False


class ChunkSearchArgs(StrictArgs):
    query: str = Field(min_length=1, max_length=2000)
    paper_id: str | None = Field(default=None, max_length=300)
    k: int = Field(default=8, ge=1, le=30)
    candidate_pool: bool = False
    bridge: bool = False


class ChunkIdArgs(StrictArgs):
    chunk_id: str = Field(min_length=1, max_length=400)


class ChunkContextArgs(StrictArgs):
    chunk_id: str = Field(min_length=1, max_length=400)
    radius: int = Field(default=1, ge=1, le=3)


class ExternalSearchArgs(StrictArgs):
    query: str = Field(min_length=1, max_length=2000)
    sources: list[str] = Field(
        default_factory=lambda: ["arxiv", "openalex", "semantic_scholar"],
        max_length=3,
    )
    limit: int = Field(default=10, ge=1, le=30)


class RelationCreateArgs(StrictArgs):
    relation_type: str = Field(pattern="^(BELONGS_TO|PROPOSES|COMPARES_WITH|IMPROVES_ON)$")
    source_type: str = Field(pattern="^(Paper|Method)$")
    source_id: str = Field(min_length=1, max_length=300)
    target_type: str = Field(pattern="^(Direction|Method)$")
    target_id: str = Field(min_length=1, max_length=300)
    reason: str = Field(default="", max_length=2000)



class MaterialReadArgs(StrictArgs):
    material_id: str = Field(min_length=1, max_length=36)
    cursor: str | None = Field(default=None, max_length=30)
    max_chars: int = Field(default=8000, ge=1, le=12000)


class DraftReadArgs(StrictArgs):
    path: str | None = Field(default=None, min_length=1, max_length=300,
        description="Omit to list chapters; otherwise a relative text file in the Run-pinned draft.")
    cursor: int = Field(default=0, ge=0, description="Outline index or text character offset returned by the previous page.")
    max_chars: int = Field(default=8000, ge=1, le=12000)
