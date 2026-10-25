"""User-owned persistent files, guarded by the execution lock and content CAS."""
from __future__ import annotations

import hashlib
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import text

from app.config import settings
from app.db import lease_session_factory, await_db_cleanup
from app.workspaces.service import lock_key, safe_path


def user_root(user_id: str) -> Path:
    return Path(settings.sandbox_storage_root).absolute() / "users" / hashlib.sha256(user_id.encode()).hexdigest()


def checked(root: Path, name: str = "") -> Path:
    target = root / safe_path(name) if name else root
    # Check every ancestor including the configured root. Reject junctions too.
    for part in (target, *target.parents):
        if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
            raise HTTPException(409, "Symlinks and junctions are not allowed")
    return target


@asynccontextmanager
async def manual_write(user_id: str):
    """Never queue a human edit behind a running task: return a visible 423."""
    async with lease_session_factory() as session:
        acquired = await session.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": lock_key(user_id)})
        if not acquired:
            raise HTTPException(423, "Workspace is busy executing a task")
        try:
            yield
        finally:
            await await_db_cleanup(session.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key(user_id)}))


def revision(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_checked(root: Path, name: str) -> bytes:
    path = checked(root, name)
    if not path.is_file():
        raise HTTPException(404, "File not found")
    return path.read_bytes()


def compare(path: Path, expected: str | None):
    current = revision(path.read_bytes()) if path.is_file() else None
    if current != expected:
        raise HTTPException(409, "File version changed; refresh before editing")


def atomic_write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(".upload-" + uuid.uuid4().hex)
    try:
        with temp.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


class SharedFiles:
    def root(self, user_id: str) -> Path:
        return checked(user_root(user_id) / "shared")

    def list(self, user_id: str):
        root = self.root(user_id)
        if not root.exists():
            return []
        result = []
        for folder, directories, names in os.walk(root, followlinks=False):
            for name in [*directories, *names]:
                checked(root, (Path(folder) / name).relative_to(root).as_posix())
            for name in names:
                path = Path(folder) / name
                data = path.read_bytes()
                result.append({"path": path.relative_to(root).as_posix(), "size_bytes": len(data), "version": revision(data)})
        return sorted(result, key=lambda item: item["path"])

    def read(self, user_id: str, name: str):
        return read_checked(self.root(user_id), name)

    async def put(self, user_id: str, name: str, data: bytes, expected: str | None):
        if len(data) > settings.workspace_max_material_bytes:
            raise HTTPException(413, "Shared file is too large")
        async with manual_write(user_id):
            path = checked(self.root(user_id), name)
            compare(path, expected)
            atomic_write(path, data)
        return {"path": name, "version": revision(data), "size_bytes": len(data)}

    async def rename(self, user_id: str, name: str, target: str, expected: str):
        async with manual_write(user_id):
            root = self.root(user_id)
            source, destination = checked(root, name), checked(root, target)
            if not source.is_file():
                raise HTTPException(404, "File not found")
            compare(source, expected)
            if destination.exists():
                raise HTTPException(409, "Destination already exists")
            destination.parent.mkdir(parents=True, exist_ok=True)
            source.rename(destination)
        return {"path": target, "version": expected}

    async def delete(self, user_id: str, name: str, expected: str):
        async with manual_write(user_id):
            path = checked(self.root(user_id), name)
            if not path.is_file():
                raise HTTPException(404, "File not found")
            compare(path, expected)
            path.unlink()


shared_files = SharedFiles()
