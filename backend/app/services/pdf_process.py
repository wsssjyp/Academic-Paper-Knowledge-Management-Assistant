"""Supervised, bounded, spawn-only execution of local PyMuPDF operations."""
from __future__ import annotations

import asyncio
import logging
import multiprocessing
import os
import stat
import time
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from app.services.parser_resources import ParserLimits, ParserResourceError, resources as default_resources

logger = logging.getLogger(__name__)


def _workspace_size(root, source):
    """Count regular files without traversing symlinks or materializing listings."""
    total = 0
    root, source = Path(root).absolute(), Path(source).absolute()
    pending = [root]
    while pending:
        folder = pending.pop()
        try:
            if not stat.S_ISDIR(folder.lstat().st_mode):
                continue
            entries = os.scandir(folder)
        except FileNotFoundError:
            continue
        with entries:
            for entry in entries:
                try:
                    # Refresh sizes from the file itself. Windows directory
                    # enumeration can report stale sizes for still-open writers.
                    info = os.stat(entry.path, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    pending.append(Path(entry.path))
                elif stat.S_ISREG(info.st_mode):
                    total += info.st_size
    if not source.is_relative_to(root):
        info = source.lstat()
        if stat.S_ISREG(info.st_mode):
            total += info.st_size
    return total


def _child(connection, operation, path, root, state, values, parent_pid):
    """Only plain paths/config travel across the process boundary."""
    import threading
    from app.config import settings
    from app.services import mineru
    # The parent may disappear without normal cancellation (SIGKILL, crash).
    # A daemon watcher prevents surviving workers and Ghostscript descendants.
    def watch_parent():
        import psutil
        while True:
            time.sleep(.5)
            if not psutil.pid_exists(parent_pid) or os.getppid() != parent_pid:
                for process in psutil.Process().children(recursive=True):
                    with suppress(psutil.Error):
                        process.kill()
                os._exit(73)
    threading.Thread(target=watch_parent, daemon=True).start()
    try:
        limits = ParserLimits.model_validate(values)
        settings.mineru_max_bytes = limits.batch_pdf_bytes
        settings.mineru_max_pages = limits.batch_pdf_pages
        settings.parser_max_pages = limits.max_pages
        settings.parser_max_batches = limits.max_batches
        settings.parser_workspace_bytes = limits.workspace_bytes
        settings.pdf_preprocess_strategy = limits.preprocess_strategy
        settings.ghostscript_executable = limits.ghostscript_executable
        settings.ghostscript_timeout = limits.ghostscript_timeout
        if operation == "inspect":
            result = mineru.inspect_pdf(Path(path))
            # Metadata only. No extracted document body is returned by inspection.
            if len(result.model_dump_json().encode("utf-8")) > 1024**2:
                raise ValueError("PDF metadata exceeds IPC limit")
            connection.send((True, result.model_dump(mode="json")))
        elif operation == "prepare":
            destination = Path(root)
            destination.mkdir(parents=True, exist_ok=True)
            mineru.prepare_batches(Path(path), destination, state, destination / "manifest.json")
            # Return only a reference: a 1024-batch manifest may exceed pipe buffers.
            connection.send((True, {"manifest_ref": str(destination / "manifest.json")}))
        else:
            raise ValueError("unsupported PDF operation")
    except BaseException as exc:
        with suppress(Exception):
            connection.send((False, {"type": type(exc).__name__, "message": str(exc)[:2000]}))
    finally:
        connection.close()


def _terminate(process):
    import psutil
    if process.pid is None:
        return
    try:
        descendants = psutil.Process(process.pid).children(recursive=True)
    except psutil.Error:
        descendants = []
    for descendant in reversed(descendants):
        with suppress(psutil.Error):
            descendant.kill()
    if process.is_alive():
        process.kill()
    process.join(timeout=5)
    for descendant in descendants:
        with suppress(psutil.Error):
            descendant.wait(timeout=2)


async def run_pdf(operation, path, *, root=None, state=None, limits=None, resources=None):
    """Run a named operation with a deployment CPU lease and RSS watchdog.

    Tests may explicitly inject a resource provider; production never silently
    changes to local-only execution when PostgreSQL is unavailable.
    """
    import json
    import psutil
    from app.models.paper import ParsedPaper
    limits = limits or ParserLimits.from_settings()
    provider = resources if resources is not None else default_resources
    if operation not in {"inspect", "prepare"}:
        raise ValueError("unsupported PDF operation")
    if operation == "prepare" and root is None:
        raise ValueError("prepare requires an artifact root")
    async with provider.capacity("cpu", "pdf:" + str(uuid4()), limits):
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=_child,
            args=(sender, operation, str(Path(path).resolve()), str(root) if root else None,
                  state or {}, limits.model_dump(), os.getpid()), daemon=False)
        started, peak_rss, outcome = time.monotonic(), 0, "completed"
        next_storage_check = started
        try:
            process.start()
            sender.close()
            deadline = time.monotonic() + limits.pdf_timeout
            while True:
                if time.monotonic() >= deadline:
                    raise ParserResourceError("pdf_process_timeout", 422)
                if operation == "prepare" and time.monotonic() >= next_storage_check:
                    used = await asyncio.to_thread(_workspace_size, root, path)
                    if used > limits.workspace_bytes:
                        raise ParserResourceError("parser_workspace_exceeded", 507)
                    next_storage_check = time.monotonic() + .5
                try:
                    native = psutil.Process(process.pid)
                    rss = native.memory_info().rss
                    for child in native.children(recursive=True):
                        with suppress(psutil.Error):
                            rss += child.memory_info().rss
                    peak_rss = max(peak_rss, rss)
                    if rss > limits.pdf_rss_bytes:
                        raise ParserResourceError("pdf_process_memory_exceeded", 422)
                except psutil.NoSuchProcess:
                    pass
                if receiver.poll():
                    try:
                        success, value = receiver.recv()
                    except EOFError as exc:
                        raise ParserResourceError("pdf_process_crashed", 422) from exc
                    if not success:
                        raise ValueError("PDF " + value["type"] + ": " + value["message"])
                    if operation == "inspect":
                        return ParsedPaper.model_validate(value)
                    # A fast writer can finish between watchdog ticks.
                    if await asyncio.to_thread(_workspace_size, root, path) > limits.workspace_bytes:
                        raise ParserResourceError("parser_workspace_exceeded", 507)
                    manifest = Path(value["manifest_ref"])
                    if manifest.stat().st_size > 4 * 1024**2:
                        raise ParserResourceError("pdf_manifest_exceeded", 422)
                    return await asyncio.to_thread(lambda: json.loads(manifest.read_text(encoding="utf-8")))
                if not process.is_alive():
                    raise ParserResourceError("pdf_process_crashed", 422)
                await asyncio.sleep(.1)
        except BaseException as exc:
            outcome = getattr(exc, "code", "cancelled" if isinstance(exc, asyncio.CancelledError) else type(exc).__name__)
            raise
        finally:
            # Completion/cancellation/lease-loss all synchronously reap native work.
            _terminate(process)
            receiver.close()
            sender.close()
            process.close()
            logger.info("pdf_process operation=%s elapsed_seconds=%.3f peak_tree_rss=%d status=%s",
                        operation, time.monotonic() - started, peak_rss, outcome)
