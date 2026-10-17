"""Content-addressed managed releases; user files are never garbage-collected."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
from uuid import uuid4


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def relative_path(value: str) -> str:
    path = PurePosixPath(value)
    if not value or "\\" in value or path.is_absolute() or any(p in {"", ".", ".."} for p in value.split("/")):
        raise ValueError("Invalid managed path")
    return str(path)


def durable_write(path: Path, data: bytes):
    with path.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def atomic_json(path: Path, body: dict):
    temporary = path.with_name(".publish-" + uuid4().hex)
    durable_write(temporary, json.dumps(body, ensure_ascii=False, sort_keys=True).encode())
    os.replace(temporary, path)


class ManifestPublisher:
    """Caller holds the user lease. Publish only completely verified releases."""
    def __init__(self, root: Path):
        self.root = root

    def publish(self, files: dict[str, bytes], *, versions: dict[str, str], entry: str) -> dict:
        entry = relative_path(entry)
        records = [{"path": relative_path(path), "size": len(data), "sha256": digest(data)}
                   for path, data in sorted(files.items())]
        if entry not in files:
            raise ValueError("Manifest entry is missing")
        body = {"files": records, "versions": versions, "entry": entry}
        encoded = json.dumps(body, ensure_ascii=False, sort_keys=True).encode()
        release = digest(encoded)
        objects = self.root / "objects"
        target = self.root / "releases" / release
        objects.mkdir(parents=True, exist_ok=True)
        target.mkdir(parents=True, exist_ok=True)
        atomic_json(self.root / "sync.json", {"status": "preparing", "release": release,
            "previous": self.current()})
        transferred = []
        for record in records:
            data = files[record["path"]]
            blob = objects / record["sha256"]
            if blob.exists():
                if blob.is_symlink() or digest(blob.read_bytes()) != record["sha256"]:
                    raise ValueError("Corrupt manifest cache")
            else:
                temp = objects / (".prepare-" + uuid4().hex)
                durable_write(temp, data)
                os.replace(temp, blob)
                transferred.append(record["path"])
            output = target / record["path"]
            output.parent.mkdir(parents=True, exist_ok=True)
            if output.is_symlink() or not output.resolve().is_relative_to(target.resolve()):
                raise ValueError("Managed release contains unsafe paths")
            if output.exists() and digest(output.read_bytes()) != record["sha256"]:
                raise ValueError("Immutable release is corrupt")
            if not output.exists():
                durable_write(output, blob.read_bytes())
        manifest = target / "manifest.json"
        durable_write(manifest, encoded)
        atomic_json(self.root / "current.json", {"release": release})
        atomic_json(self.root / "sync.json", {"status": "published", "release": release})
        return {**body, "release": release, "directory": str(target), "transferred": transferred}

    def current(self) -> dict | None:
        pointer = self.root / "current.json"
        return json.loads(pointer.read_text(encoding="utf-8")) if pointer.exists() else None
