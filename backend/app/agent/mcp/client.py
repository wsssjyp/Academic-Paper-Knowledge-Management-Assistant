"""Official MCP client: discovered business proxies, no local fallback."""
import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import Tool
from pydantic import BaseModel, ValidationError
from jsonschema import ValidationError as SchemaValidationError
from app.config import settings
from app.agent.tools.capabilities import ToolContext, ToolRegistry, ToolSpec
from app.mcp_tools.contracts import CONTRACTS, MCPUnavailable, ToolFailure
from app.mcp_tools.security import issue_token, operation_id, secret

class MCPClientManager:
    def __init__(self, url: str | None = None) -> None:
        self.url = url or settings.mcp_internal_url

    def validate_config(self) -> None:
        secret()
        if settings.mcp_servers.strip() or settings.mcp_tool_allowlist.strip():
            raise RuntimeError("Legacy MCP_SERVERS/MCP_TOOL_ALLOWLIST must be removed; use MCP_INTERNAL_URL")
        if not self.url.startswith(("http://", "https://")):
            raise RuntimeError("MCP_INTERNAL_URL must use HTTP or HTTPS")

    @asynccontextmanager
    async def session(self, claims: dict[str, Any], timeout: float = 10):
        token = issue_token(claims)
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"},
                                     timeout=timeout, follow_redirects=True) as http_client:
            async with streamable_http_client(self.url, http_client=http_client) as (read, write, _):
                async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=timeout)) as session:
                    initialized = await session.initialize()
                    if initialized.protocolVersion != "2025-11-25":
                        raise MCPUnavailable("contract_incompatible", "MCP protocol version is incompatible")
                    yield session

    async def discover(self) -> dict[str, Tool]:
        self.validate_config()
        found: dict[str, Tool] = {}
        try:
            async with self.session({"scope": "discovery"}, settings.mcp_timeout_seconds) as session:
                cursor = None
                cursors: set[str] = set()
                while True:
                    page = await session.list_tools(cursor=cursor)
                    for tool in page.tools:
                        if tool.name in found:
                            raise MCPUnavailable("contract_incompatible", "Duplicate MCP tool")
                        found[tool.name] = tool
                    cursor = page.nextCursor
                    if not cursor:
                        break
                    if cursor in cursors:
                        raise MCPUnavailable("contract_incompatible", "Repeated MCP pagination cursor")
                    cursors.add(cursor)
            if set(found) != set(CONTRACTS):
                raise MCPUnavailable("contract_incompatible", "MCP tool set is incomplete or unexpected")
            for name, contract in CONTRACTS.items():
                tool = found[name]
                if (tool.inputSchema != contract.args.model_json_schema()
                    or tool.outputSchema != contract.result.model_json_schema()
                    or (tool.meta or {}).get("paper-assistant/policy") != contract.policy()):
                    raise MCPUnavailable("contract_incompatible", f"Incompatible tool contract: {name}")
            return found
        except MCPUnavailable:
            raise
        except Exception:
            raise MCPUnavailable("service_unavailable", "Internal MCP service is unavailable") from None

    def claims(self, context: ToolContext) -> dict[str, Any]:
        return {"run_id": context.root_run_id or context.run_id, "execution_id": context.run_id,
                "user_id": context.user_id, "allowed_tools": context.allowed_tools,
                "read_only": context.read_only_scope}

    async def query_operation(self, context: ToolContext) -> dict[str, Any]:
        identifier = operation_id(context.root_run_id or context.run_id, context.run_id, context.tool_call_id)
        url = self.url.rsplit("/mcp", 1)[0] + f"/internal/tool-operations/{identifier}"
        async with httpx.AsyncClient(timeout=settings.mcp_timeout_seconds) as client:
            response = await client.get(url, headers={"Authorization": f"Bearer {issue_token(self.claims(context))}"})
        if response.status_code == 404:
            return {"status": "not_started"}
        response.raise_for_status()
        return response.json()

    async def execute(self, name: str, args: BaseModel, context: ToolContext) -> dict[str, Any]:
        contract = CONTRACTS[name]
        identifier = operation_id(context.root_run_id or context.run_id, context.run_id, context.tool_call_id)
        for attempt in range(2):
            try:
                async with self.session(self.claims(context), contract.timeout + 5) as session:
                    response = await session.call_tool(name, args.model_dump(),
                        meta={"operation_id": identifier, "tool_call_id": context.tool_call_id})
                payload = response.structuredContent
                if response.isError:
                    error = (payload or {}).get("error", {})
                    code = error.get("code", "contract_incompatible")
                    if code in {"service_unavailable", "timeout", "contract_incompatible"}:
                        raise MCPUnavailable(code, error.get("message", "MCP execution failed"))
                    raise ToolFailure(code, error.get("message", "MCP tool rejected the request"))
                if payload is None:
                    raise MCPUnavailable("contract_incompatible", "Missing structured tool result")
                return contract.result.model_validate(payload).model_dump(mode="json")
            except ToolFailure as exc:
                if not isinstance(exc, MCPUnavailable):
                    raise
                if exc.code == "contract_incompatible":
                    raise
            except (ValidationError, SchemaValidationError):
                raise MCPUnavailable("contract_incompatible", "Invalid MCP tool result") from None
            except Exception:
                pass
            if not contract.read_only:
                try:
                    record = await self.query_operation(context)
                    if record["status"] == "succeeded":
                        return contract.result.model_validate(record["result"]).model_dump(mode="json")
                    if record["status"] == "failed" and record.get("error") in {"timeout", "service_unavailable"}:
                        pass
                    elif record["status"] not in {"pending", "not_started"}:
                        raise MCPUnavailable("unknown_result", "Write outcome needs reconciliation")
                except Exception:
                    raise MCPUnavailable("unknown_result", "Write outcome needs reconciliation before retry") from None
            if attempt == 0:
                await asyncio.sleep(0.25)
        raise MCPUnavailable("service_unavailable", "Internal MCP service is unavailable; retry the run")

    async def load(self, registry: ToolRegistry) -> list[str]:
        found = await self.discover()
        for name, contract in CONTRACTS.items():
            async def handler(args: BaseModel, context: ToolContext, tool_name: str = name) -> dict[str, Any]:
                return await self.execute(tool_name, args, context)
            registry.register(ToolSpec(name=name, description=found[name].description or contract.description,
                args_schema=contract.args, handler=handler, read_only=contract.read_only,
                requires_approval=not contract.read_only, idempotent=False,
                timeout_seconds=(contract.timeout + 5) * 3, visibility=contract.visibility,
                intents=contract.intents, modes=contract.modes, remote=True))
        return list(found)
