"""Deprecated recommendation endpoint; research now uses conversation runs."""
from fastapi import APIRouter, Depends, HTTPException
from app.auth import get_current_user
from app.models.orm import User
router = APIRouter(prefix="/api/v2/recommendations", tags=["recommendations"])

@router.post("")
async def create_recommendations(current_user: User = Depends(get_current_user)):
    raise HTTPException(410, "Use POST /api/v2/threads/{thread_id}/runs for research conversations")
