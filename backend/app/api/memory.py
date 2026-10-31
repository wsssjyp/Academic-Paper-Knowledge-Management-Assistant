"""Authenticated work-note UI endpoints, independent of sandbox state."""
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from app.auth import get_current_user
from app.models.orm import User
from app.agent.memory.updates import notes_service
from typing import Literal

router = APIRouter(prefix="/api/v2/memory", tags=["memory"])


async def memory_resources():
    from app.agent.resources import agent_resources
    await agent_resources.initialize()
    notes_service.bind_store(agent_resources.store)


router.dependencies.append(Depends(memory_resources))


class AchievementEdit(BaseModel):
    project_id: str | None = None
    base_revision: int = Field(ge=0)
    content: str = Field(max_length=200000)


class ChapterEdit(BaseModel):
    base_revision: int = Field(ge=0)
    draft_revision: int | None = Field(default=None, ge=0)
    status: Literal['未开始', '提纲', '初稿', '修改中', '待核对', '待复核', '已确认']
    thinking: str = Field(max_length=4000)
    completed: str = Field(max_length=4000)
    remaining: str = Field(max_length=4000)
    next_action: str = Field(max_length=4000)


@router.put('/projects/{project_id}/chapters/{chapter_id}')
async def edit_chapter(project_id: str, chapter_id: str, payload: ChapterEdit,
                       user: User = Depends(get_current_user)):
    return await notes_service.edit_chapter(user.id, project_id, chapter_id, **payload.model_dump())


@router.get("/achievement")
async def achievement(project_id: str | None = None, user: User = Depends(get_current_user)):
    return await notes_service.get(user.id, project_id)


@router.put("/achievement")
async def edit(payload: AchievementEdit, user: User = Depends(get_current_user)):
    return await notes_service.edit(user.id, payload.project_id,
        base_revision=payload.base_revision, content=payload.content)


@router.get("/achievement/revisions")
async def revisions(project_id: str | None = None, limit: int = Query(50, ge=1, le=200),
                    user: User = Depends(get_current_user)):
    return await notes_service.revisions(user.id, project_id, limit)


@router.post("/update-jobs/{job_id}/retry")
async def retry(job_id: str, user: User = Depends(get_current_user)):
    return await notes_service.retry(user.id, job_id)
