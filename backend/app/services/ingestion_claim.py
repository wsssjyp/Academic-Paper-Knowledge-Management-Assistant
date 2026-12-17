"""Cross-process ingestion claims on the shared upload filesystem."""
from __future__ import annotations

import asyncio
import os
import re
from contextlib import asynccontextmanager

from app.config import settings


@asynccontextmanager
async def paper_claim(paper_id: str, *, wait: bool = True):
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,160}", paper_id):
        raise ValueError("invalid paper identity")
    folder = settings.upload_path / "parsed" / ".claims"
    folder.mkdir(parents=True, exist_ok=True)
    # The file stays in place; unlinking a lock file would allow separate inodes.
    with (folder / (paper_id + ".lock")).open("a+b") as handle:
        handle.seek(0, 2)
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (BlockingIOError, PermissionError, OSError) as exc:
                if exc.errno not in (11, 13, 35, 36):
                    raise
                if not wait:
                    yield False
                    return
                await asyncio.sleep(.1)
        try:
            yield True
        finally:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
