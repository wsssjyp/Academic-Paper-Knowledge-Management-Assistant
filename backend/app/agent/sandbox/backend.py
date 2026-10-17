"""Exact DeepAgents 0.7.23 adapter for OpenSandbox SDK 1.1.1.

The control daemon can run as root; every payload uses uid/gid 1000 and the
immutable offline runner. Never call execd's privileged filesystem API.
"""
from __future__ import annotations

import asyncio
import base64
import json
import shlex
from uuid import uuid4
from datetime import timedelta
from typing import Any

from deepagents.backends.sandbox import BaseSandbox
from deepagents.backends.protocol import ExecuteResponse, FileDownloadResponse, FileUploadResponse
from opensandbox.models.execd import RunCommandOpts


def sync(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    coro.close()
    raise RuntimeError("Use the async sandbox API inside the runtime event loop")


class OpenSandboxBackend(BaseSandbox):
    def __init__(self, sandbox: Any, command_timeout: int = 60, *, scope: dict | None = None, aliases: dict | None = None):
        self.sandbox = sandbox
        self.command_timeout = min(60, command_timeout)
        self.scope = scope
        self.aliases = aliases

    @property
    def id(self) -> str:
        return str(self.sandbox.id)

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        return sync(self.aexecute(command, timeout=timeout))

    async def _call(self, payload: dict, timeout: int | None = None) -> ExecuteResponse:
        if self.scope is not None:
            payload = {**payload, "scope": self.scope}
        if self.aliases is not None:
            payload = {**payload, "aliases": self.aliases}
        seconds = min(self.command_timeout, timeout or self.command_timeout)
        cwd = self.scope["cwd"] if self.scope else "/workspace/candidate"
        encoded = base64.b64encode(json.dumps(payload).encode()).decode()
        result = await asyncio.wait_for(self.sandbox.commands.run(
            shlex.join(["/usr/bin/python3", "/opt/paper/offline_runner.py", encoded]),
            opts=RunCommandOpts(uid=1000, gid=1000, working_directory=cwd,
                                timeout=timedelta(seconds=seconds),
                                envs={"HOME": cwd, "TMPDIR": cwd, "PYTHONDONTWRITEBYTECODE": "1"}),
        ), timeout=seconds + 5)
        if result.exit_code is None:
            raise RuntimeError("Remote execution outcome unknown; quarantine required")
        output = result.text
        output += "".join(item.text for item in result.logs.stderr)
        if result.error:
            output += "\n" + str(result.error)
        return ExecuteResponse(output=output[:120000], exit_code=result.exit_code,
                               truncated=len(output) > 120000)

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        return await self._call({"op": "execute", "command": command}, timeout)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return sync(self.aupload_files(files))

    async def aupload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        responses = []
        for path, content in files:
            try:
                if len(content) > 50 * 1024 * 1024:
                    raise ValueError("file_too_large")
                transfer = uuid4().hex
                chunks = [content[offset:offset + 32768] for offset in range(0, len(content), 32768)] or [b""]
                for index, chunk in enumerate(chunks):
                    result = await self._call({"op": "upload", "path": path, "transfer": transfer,
                                              "first": index == 0, "last": index == len(chunks) - 1,
                                              "content": base64.b64encode(chunk).decode()})
                    if result.exit_code != 0:
                        break
                responses.append(FileUploadResponse(path=path, error=None if result.exit_code == 0 else "permission_denied"))
            except (TimeoutError, asyncio.CancelledError):
                raise  # ambiguous writes must be quarantined by the manager
            except (ValueError, PermissionError):
                responses.append(FileUploadResponse(path=path, error="file_operation_failed"))
        return responses

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return sync(self.adownload_files(paths))

    async def adownload_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        responses = []
        for path in paths:
            try:
                stat = await self._call({"op": "stat", "path": path})
                if stat.exit_code != 0:
                    raise ValueError("file_not_found")
                size = int(stat.output.strip())
                if size < 0 or size > 50 * 1024 * 1024:
                    raise ValueError("file_too_large")
                chunks = []
                for offset in range(0, size, 32768):
                    result = await self._call({"op": "download", "path": path, "offset": offset})
                    if result.exit_code != 0 or result.truncated:
                        raise ValueError("file_operation_failed")
                    chunks.append(base64.b64decode(result.output.strip(), validate=True))
                content = b"".join(chunks)
                if len(content) != size:
                    raise ValueError("file_changed_during_download")
                responses.append(FileDownloadResponse(path=path, content=content))
            except (TimeoutError, asyncio.CancelledError):
                raise
            except (ValueError, PermissionError):
                responses.append(FileDownloadResponse(path=path, error="file_operation_failed"))
        return responses
