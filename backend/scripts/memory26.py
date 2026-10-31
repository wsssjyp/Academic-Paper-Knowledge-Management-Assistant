"""Explicit phase26 maintenance; never called by application startup.

Examples (from backend):
  python scripts/memory26.py evaluate --split holdout
  python scripts/memory26.py preview-import --user USER --project PROJECT
  python scripts/memory26.py import --user USER --project PROJECT --apply
  python scripts/memory26.py init-index --apply
  python scripts/memory26.py rebuild-index --user USER --project PROJECT --apply
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def parser():
    root = argparse.ArgumentParser(description="Phase26 explicit memory maintenance")
    commands = root.add_subparsers(dest="command", required=True)
    evaluate = commands.add_parser("evaluate")
    evaluate.add_argument("--corpus")
    evaluate.add_argument("--split", choices=["all", "development", "holdout"], default="holdout")
    evaluate.add_argument("--output")
    init = commands.add_parser("init-index")
    init.add_argument("--apply", action="store_true")
    for command in ("preview-import", "import", "rebuild-index", "tidy"):
        item = commands.add_parser(command)
        item.add_argument("--user", required=True)
        item.add_argument("--project", required=True)
        item.add_argument("--apply", action="store_true")
        item.add_argument("--cursor")
        item.add_argument("--limit", type=int, default=20)
    return root


async def run(args):
    if args.command == "evaluate":
        from app.agent.memory.evaluation import evaluate_cases, load_cases
        result = evaluate_cases(load_cases(args.corpus), split=args.split)
        if args.output:
            Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return {key: value for key, value in result.items() if key != "pairs"}
    if args.command == "init-index":
        if not args.apply:
            return {"preview": True, "action": "Initialize a versioned memory collection and payload indexes"}
        from app.agent.memory.index import memory_index
        space = await memory_index.initialize()
        return {"collection": space.collection, "manifest": space.manifest}
    from app.agent.memory.maintenance import preview_import, import_page, rebuild_index, merge_suggestions, maintain_memory
    if args.command == "preview-import" or (args.command == "import" and not args.apply):
        return await preview_import(args.user, args.project, cursor=args.cursor, limit=args.limit)
    if args.command == "import":
        return await import_page(args.user, args.project, cursor=args.cursor, limit=args.limit)
    if args.command == "rebuild-index":
        if not args.apply:
            return {"preview": True, "user_id": args.user, "project_id": args.project,
                    "action": "Requeue currently active entries; no collection deletion"}
        return await rebuild_index(args.user, args.project)
    from app.agent.memory.structured import structured_memory
    entries = await structured_memory.candidates(args.user, args.project)
    result = {"merge_suggestions": merge_suggestions(entries), "automatic_semantic_merge": False,
              "preview": not args.apply}
    if args.apply:
        result = {**await maintain_memory(args.user, args.project, limit=args.limit), "preview": False}
    return result


async def main():
    args = parser().parse_args()
    try:
        print(json.dumps(await run(args), ensure_ascii=False, indent=2, default=str))
    finally:
        if "app.agent.memory.index" in sys.modules:
            from app.agent.memory.index import memory_index
            await memory_index.close()


if __name__ == "__main__":
    asyncio.run(main())
