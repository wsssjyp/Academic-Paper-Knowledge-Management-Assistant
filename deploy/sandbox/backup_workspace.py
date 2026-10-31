"""Copy an offline workspace to a new backup, verifying every file hash.

Run only after API/workers stop. Existing source and destination are never replaced.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil


def manifest(root: Path) -> dict[str, str]:
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Source must be a regular directory")
    result = {}
    for item in sorted(root.rglob("*")):
        if item.is_symlink():
            raise ValueError("Refusing workspace symlink")
        if item.is_file():
            digest = hashlib.sha256()
            with item.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            result[item.relative_to(root).as_posix()] = digest.hexdigest()
        elif not item.is_dir():
            raise ValueError("Refusing special workspace file")
    return result


def backup(source: Path, destination: Path) -> dict[str, str]:
    source, destination = source.resolve(strict=True), destination.absolute()
    if destination.exists() or destination.is_symlink():
        raise ValueError("Backup destination must not exist")
    if destination.resolve().is_relative_to(source):
        raise ValueError("Backup destination must be outside the source")
    before = manifest(source)
    shutil.copytree(source, destination)
    copied, after = manifest(destination), manifest(source)
    if before != copied or before != after:
        raise RuntimeError("Workspace changed or backup hash verification failed; do not switch storage")
    # Keep the manifest outside copied data so the backup can be verified again.
    with destination.with_name(destination.name + ".manifest.json").open("x", encoding="utf-8") as stream:
        json.dump({"source": str(source), "files": before}, stream, ensure_ascii=False, indent=2)
    return before


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    print(f"Verified backup: {len(backup(args.source, args.destination))} files")
