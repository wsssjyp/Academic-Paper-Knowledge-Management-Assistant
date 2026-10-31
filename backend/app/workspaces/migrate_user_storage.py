"""Offline copy-only migration. Never switches application configuration."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4


def migrate(source: Path, target: Path, *, apply: bool = False) -> dict:
    source, target = source.resolve(strict=True), target.resolve()
    if not source.is_dir() or target.is_relative_to(source) or source.is_relative_to(target):
        raise ValueError("Migration roots must be separate directories")
    rows = []
    for path in sorted(source.rglob("*")):
        if path.is_symlink():
            raise ValueError("Migration refuses symbolic links")
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        output = target / relative
        for parent in (output, *output.parents):
            if parent.is_symlink():
                raise ValueError("Destination contains symbolic links")
            if parent == target:
                break
        data = path.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        if output.exists() and (not output.is_file() or hashlib.sha256(output.read_bytes()).hexdigest() != sha):
            raise ValueError(f"Migration conflict: {relative}")
        rows.append((relative, sha, len(data), output.exists()))
    # Validate every conflict before copying any file. Re-entry checks every hash.
    if apply:
        for relative, sha, _, exists in rows:
            if exists:
                continue
            output = target / relative
            output.parent.mkdir(parents=True, exist_ok=True)
            temporary = output.parent / (".migrate-" + uuid4().hex)
            data = (source / relative).read_bytes()
            if hashlib.sha256(data).hexdigest() != sha:
                raise ValueError("Source changed during migration")
            temporary.write_bytes(data)
            try:
                # Hard-link creation is atomic and refuses an existing target.
                os.link(temporary, output)
            finally:
                temporary.unlink(missing_ok=True)
    return {"applied": apply, "files": [{"path": str(p), "sha256": h, "size": s, "existing": e} for p,h,s,e in rows]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(migrate(args.source, args.target, apply=args.apply), ensure_ascii=False, indent=2))
