"""Compatibility entry point that re-exports the v2 FastAPI application."""

from app.v2.main import app

__all__ = ["app"]
