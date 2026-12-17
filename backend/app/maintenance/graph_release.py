"""Inspect or switch the published graph generation."""

import argparse
import asyncio
import json

from sqlalchemy import select

from app.db import session_scope
from app.models.orm import GraphRelease
from app.config import settings
from app.maintenance.graph_reconcile import _find_drift, _find_orphans
from app.services.graph_generation import (
    ensure_release, generation_query, no_pending_projections, publish_generation,
    record_verification, validate_generation, write_generations,
)
from app.services.graph_lineage import _read_candidates
from app.services.graph_retrieval import driver


async def verify_generation(generation, *, page_size=50):
    generation = validate_generation(generation)
    if not settings.graph_projection_enabled or generation != settings.graph_mirror_generation:
        raise ValueError("verification requires the enabled, configured graph mirror")
    async with session_scope() as session:
        await ensure_release(session)
        release = await session.get(GraphRelease, 1)
        sequence = release.change_sequence
        if generation == release.active_generation:
            raise ValueError("verification target is already active")
        if not await session.scalar(select(no_pending_projections())):
            raise ValueError("projection tasks are pending")
    constraints = {
        generation_query(name, generation)
        for name in ("research_paper_id", "research_tag_key")
    }
    counts = {}
    async with driver() as graph:
        # The constraint names and schema are isolated by the same renderer as writes.
        rows = await _read_candidates(
            graph,
            "SHOW CONSTRAINTS YIELD name WHERE name IN $names RETURN name",
            generation=generation, names=sorted(constraints),
        )
        if {row["name"] for row in rows} != constraints:
            raise ValueError("target generation is missing projection constraints")
        for side, scan in (("postgres", _find_drift), ("neo4j", _find_orphans)):
            after = ""
            counts[side] = 0
            while True:
                async with session_scope() as session:
                    release = await session.get(GraphRelease, 1)
                    if release.change_sequence != sequence:
                        raise ValueError("paper state changed during verification")
                    ids, repairs = await scan(session, graph, after, page_size, generation)
                if repairs:
                    raise ValueError(f"{side} reconciliation found differences: {json.dumps(repairs)}")
                counts[side] += len(ids)
                if len(ids) < page_size:
                    break
                after = ids[-1]
    async with session_scope() as session:
        await record_verification(session, generation, sequence)
    return {"verified_generation": generation, "verified_sequence": sequence, "scanned": counts}


async def run(expected, target):
    async with session_scope() as session:
        if target is not None:
            await publish_generation(session, expected=expected, target=target)
        release = await session.get(GraphRelease, 1)
        return {
            "active": release.active_generation if release else settings.graph_read_generation,
            "previous": release.previous_generation if release else None,
            "worker_write_generations": write_generations(release),
            "change_sequence": release.change_sequence if release else None,
            "verified_generation": release.verified_generation if release else None,
            "verified_sequence": release.verified_sequence if release else None,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected")
    parser.add_argument("--target")
    parser.add_argument("--verify", metavar="GENERATION")
    args = parser.parse_args()
    if (args.expected is None) != (args.target is None):
        parser.error("--expected and --target must be supplied together")
    if args.verify is not None and args.target is not None:
        parser.error("--verify cannot be combined with a release switch")
    try:
        result = asyncio.run(
            verify_generation(args.verify) if args.verify is not None else run(args.expected, args.target)
        )
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
