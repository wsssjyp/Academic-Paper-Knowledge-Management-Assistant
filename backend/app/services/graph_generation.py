"""Isolate paper projections by generation within one Neo4j database."""

import re

from sqlalchemy import exists, select, update
from sqlalchemy.dialects.postgresql import insert

from app.config import GRAPH_GENERATION_PATTERN, settings
from app.models.orm import GraphRelease, utcnow
from app.models.task_dispatch import TaskDispatch

_IDENTIFIERS = re.compile(
    r":(ResearchPaper|ResearchTag|ResearchClaim|ResearchEvidence)\b"
    r"|\b(research_paper_id|research_tag_key)\b"
)


def validate_generation(value: str) -> str:
    if not re.fullmatch(GRAPH_GENERATION_PATTERN, value):
        raise ValueError("generation must contain 1–32 lowercase letters, digits or underscores and start with a letter")
    return value


def generation_query(query: str, generation: str | None = None) -> str:
    # Only these static schema identifiers change. Query data stays parameterized.
    generation = validate_generation(settings.graph_read_generation if generation is None else generation)
    if generation == "legacy":
        return query
    return _IDENTIFIERS.sub(lambda match: f"{match.group(0)}_g_{generation}", query)


def write_generations(release=None) -> tuple[str, ...]:
    return tuple(dict.fromkeys(
        value for value in (
            release.active_generation if release else settings.graph_read_generation,
            release.previous_generation if release else None,
            settings.graph_mirror_generation,
        )
        if value is not None
    ))


async def active_generation(session) -> str:
    release = await session.get(GraphRelease, 1)
    return release.active_generation if release else settings.graph_read_generation


async def ensure_release(session) -> None:
    await session.execute(insert(GraphRelease).values(
        id=1, active_generation=settings.graph_read_generation, published_at=utcnow(),
    ).on_conflict_do_nothing(index_elements=[GraphRelease.id]))


def no_pending_projections():
    return ~exists(select(1).where(
        TaskDispatch.kind == "paper_graph", TaskDispatch.consumed_at.is_(None),
    ))


async def note_projection_change(session) -> None:
    await ensure_release(session)
    await session.execute(update(GraphRelease).where(GraphRelease.id == 1).values(
        change_sequence=GraphRelease.change_sequence + 1,
        verified_generation=None, verified_sequence=None,
    ))


async def record_verification(session, generation, sequence) -> None:
    result = await session.execute(update(GraphRelease).where(
        GraphRelease.id == 1, GraphRelease.change_sequence == sequence,
        GraphRelease.active_generation != generation, no_pending_projections(),
    ).values(
        verified_generation=generation, verified_sequence=sequence,
    ).returning(GraphRelease.id))
    if result.scalar_one_or_none() is None:
        raise ValueError("paper state changed during verification or projection tasks are pending")


async def publish_generation(session, *, expected: str, target: str) -> None:
    expected = validate_generation(expected)
    target = validate_generation(target)
    if expected == target:
        raise ValueError("target is already the expected active generation")
    await ensure_release(session)
    verified = (
        (GraphRelease.verified_generation == target)
        & (GraphRelease.verified_sequence == GraphRelease.change_sequence)
        & no_pending_projections()
    )
    result = await session.execute(update(GraphRelease).where(
        GraphRelease.id == 1,
        GraphRelease.active_generation == expected,
        (GraphRelease.previous_generation == target)
        | (verified & (settings.graph_projection_enabled and target == settings.graph_mirror_generation)),
    ).values(
        active_generation=target, previous_generation=expected, published_at=utcnow(),
        verified_generation=None, verified_sequence=None,
    ).returning(GraphRelease.id))
    if result.scalar_one_or_none() is None:
        raise ValueError("active generation changed, or the mirror lacks current verification")
