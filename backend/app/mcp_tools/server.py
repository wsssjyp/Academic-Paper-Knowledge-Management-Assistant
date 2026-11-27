"""Independent authenticated MCP tool service (no Agent or Worker startup)."""
import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
from pydantic import ValidationError
from sqlalchemy import text

from app.config import settings
from app.reliability.errors import classify, detail_for, validation_detail, ReliabilityError
from app.reliability.retry import call_scope
from app.reliability.guards import service_protection
from app.db import close_db, engine, session_scope
from app.agent.tools.capabilities import ToolContext
from app.mcp_tools import business
from app.mcp_tools.contracts import CONTRACTS, CONTRACT_VERSION, ToolFailure
from app.mcp_tools.security import verify_token, operation_id, secret
from app.models.orm import PaperRelation, ToolOperation
from app.repositories.paper import paper_repository
from app.repositories.tool_operations import (
    require_run, ensure_operation, claim_write, require_write_owner,
)

logger = logging.getLogger(__name__)
HANDLERS = {
    "paper_search": business._paper_search, "search_chunks": business._search_chunks,
    "external_paper_search": business._external_search, "read_chunk": business._read_chunk,
    "get_chunk_context": business._get_chunk_context, "paper_read": business._paper_read,
    "list_papers": business._list_papers, "postgres_graph_query": business._graph_query,
}

def infer_intent(goal: str) -> str:
    text_value = goal.lower()
    for intent, words in [("search", ("搜索", "检索", "查找", "查证", "search", "find")),
                          ("read", ("阅读", "原文", "原论文", "章节", "出处", "read")),
                          ("analyse", ("分析", "比较", "对照", "总结", "analyse", "analyze")),
                          ("write", ("创建", "写入", "关系", "write", "create"))]:
        if any(word in text_value for word in words):
            return intent
    return "analyse"

def result(payload: dict[str, Any], *, error: bool = False) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
                          structuredContent=payload, isError=error)

def checked_output(name: str, payload: dict[str, Any], identifier: str) -> dict[str, Any]:
    try:
        output = CONTRACTS[name].result.model_validate({**payload, "operation_id": identifier}).model_dump(mode="json")
    except ValidationError:
        raise ToolFailure("contract_incompatible", "Tool output failed contract validation") from None
    if len(json.dumps(output, ensure_ascii=False).encode()) > settings.mcp_result_max_bytes:
        raise ToolFailure("result_too_large", "Tool result exceeds the configured size limit")
    return output


def operation_arguments(name, args):
    """Preserve the operation digest for calls saved before optional flags."""
    optional_flags = {"postgres_graph_query": ("compare_experiments",),
                      "search_chunks": ("candidate_pool", "bridge"), "paper_search": ("metadata_only",)}
    normalized = args.model_dump()
    for flag in optional_flags.get(name, ()):
        if not normalized[flag]:
            del normalized[flag]
    return normalized

async def record_failure(name: str, arguments: dict[str, Any], claims: dict[str, Any], meta: dict[str, Any], code: str) -> None:
    """Persist known rolled-back failures without overwriting committed outcomes."""
    try:
        contract = CONTRACTS[name]
        # Write failures are finalized only by the owner of the durable claim.
        # A duplicate request must never overwrite another request's outcome.
        if not contract.read_only:
            return
        args = operation_arguments(name, contract.args.model_validate(arguments))
        async with session_scope() as session:
            run = await require_run(session, str(claims.get("run_id", "")))
            execution_id = str(claims.get("execution_id", ""))
            call_id = str(meta.get("tool_call_id", ""))
            if (run.user_id != claims.get("user_id") or name not in claims.get("allowed_tools", [])
                    or meta.get("operation_id") != operation_id(run.id, execution_id, call_id)):
                return
            operation = await ensure_operation(session, run, execution_id, call_id, name, args)
            if operation.status not in {"succeeded", "rejected"}:
                operation.status = "failed"
                operation.error = code
                operation.finished_at = datetime.now(timezone.utc)
    except Exception:
        logger.warning("Could not persist MCP failure tool=%s", name)

async def execute_tool(name: str, arguments: dict[str, Any], claims: dict[str, Any], meta: dict[str, Any], *,
                       submit_graph_shadow=None) -> dict[str, Any]:
    contract = CONTRACTS.get(name)
    if contract is None:
        raise ToolFailure("unknown_tool", "Unknown business tool")
    args = contract.args.model_validate(arguments)
    normalized = operation_arguments(name, args)
    root_id = str(claims.get("run_id", ""))
    execution_id = str(claims.get("execution_id", ""))
    call_id = str(meta.get("tool_call_id", ""))
    identifier = operation_id(root_id, execution_id, call_id)
    if meta.get("operation_id") != identifier or name not in claims.get("allowed_tools", []):
        raise ToolFailure("forbidden", "Tool is outside this execution scope")
    if not contract.read_only and (claims.get("read_only") or execution_id != root_id):
        raise ToolFailure("forbidden", "Child executions cannot write")
    async with session_scope() as session:
        await session.execute(text("SELECT set_config('statement_timeout', :timeout, true)"),
                              {"timeout": str(int(contract.timeout * 1000))})
        run = await require_run(session, root_id, lock=not contract.read_only)
        if run.user_id != claims.get("user_id") or run.status != "running":
            raise ToolFailure("forbidden", "Run is not authorized to execute")
        if not contract.visible(run.mode, infer_intent(str(run.input_json.get("goal", "")))):
            raise ToolFailure("forbidden", "Tool is not available for this run")
        options = run.input_json.get("research_options") or {}
        if name == "external_paper_search" and not options.get("allow_external_search", False):
            raise ToolFailure("forbidden", "External search is disabled for this run")
        if name in {"paper_search", "search_chunks"}:
            args.k = min(args.k, max(1, min(int(options.get("retrieval_top_k", 5)), 20)))
        operation = await ensure_operation(session, run, execution_id, call_id, name, normalized)
        if operation.status == "succeeded":
            return checked_output(name, operation.result or {}, identifier)
        if operation.status == "rejected":
            raise ToolFailure("approval_required", "Operation was rejected")
        shadow_projects = settings.graph_shadow_project_ids
        shadow_allowed = not shadow_projects or run.input_json.get("project_id") in shadow_projects
        context = ToolContext(
            run_id=root_id, user_id=run.user_id, thread_id=run.thread_id,
            research_graph_generation=run.input_json.get("research_graph_generation"),
            submit_graph_shadow=submit_graph_shadow if shadow_allowed else None,
        )
        if not contract.read_only:
            # session_scope must commit ownership before business execution starts.
            attempt = await claim_write(session, operation)
        else:
            if name == "project_draft_read":
                from app.workspaces.draft_memory import read_run_draft
                output = await asyncio.wait_for(read_run_draft(session, run, args), contract.timeout)
            elif name == "project_material_read":
                from app.workspaces.material_reader import read_selected_material
                output = await asyncio.wait_for(read_selected_material(session, run, args), contract.timeout)
            else:
                output = await asyncio.wait_for(HANDLERS[name](args, context), contract.timeout)
            output = checked_output(name, output, identifier)
            operation.status = "succeeded"
            operation.result = output
            operation.finished_at = datetime.now(timezone.utc)
            return output
    return await execute_claimed_write(name, normalized, identifier, attempt, context)


async def write_business(session, name: str, arguments: dict[str, Any], context: ToolContext) -> dict[str, Any]:
    """Only invoked after durable execution ownership has been committed."""
    if name != "paper_relation_create":
        raise ToolFailure("unknown_tool", "Write handler is not registered")
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy import select
    params = {k: v for k, v in arguments.items() if k != "reason"}
    try:
        async with session.begin_nested():
            relation = await paper_repository.create_relation(session, **params,
                metadata={"reason": arguments.get("reason", ""), "created_by": context.user_id})
    except IntegrityError:
        relation = await session.scalar(select(PaperRelation).where(
            PaperRelation.relation_type == params["relation_type"],
            PaperRelation.source_type == params["source_type"],
            PaperRelation.source_id == params["source_id"][:200],
            PaperRelation.target_type == params["target_type"],
            PaperRelation.target_id == params["target_id"][:200]))
        if relation is None:
            raise ToolFailure("business_conflict", "Relation could not be resolved") from None
    return {"relation": {"id": relation.id, "type": relation.relation_type,
            "source_type": relation.source_type, "source_id": relation.source_id,
            "target_type": relation.target_type, "target_id": relation.target_id}, "evidence": []}


async def execute_claimed_write(name: str, arguments: dict[str, Any], identifier: str,
                                attempt: str, context: ToolContext) -> dict[str, Any]:
    try:
        async with session_scope() as session:
            await session.execute(text("SELECT set_config('statement_timeout', :timeout, true)"),
                                  {"timeout": str(int(CONTRACTS[name].timeout * 1000))})
            # Preserve the global Run -> operation lock order, including cancellation.
            run = await require_run(session, context.run_id, lock=True)
            if run.status != "running":
                raise ToolFailure("inactive_run", "Execution is no longer active")
            operation = await session.get(ToolOperation, identifier, with_for_update=True)
            require_write_owner(operation, attempt)
            output = checked_output(name, await write_business(session, name, arguments, context), identifier)
            operation.status = "succeeded"
            operation.result = output
            operation.business_result_id = str(output.get("relation", {}).get("id", "")) or None
            operation.finished_at = datetime.now(timezone.utc)
        return output
    except BaseException:
        # Includes cancellation. Hard process death leaves executing persisted;
        # both executing and unknown reject all automatic replay, without leases.
        try:
            async with session_scope() as session:
                await require_run(session, context.run_id, lock=True, active=False)
                operation = await session.get(ToolOperation, identifier, with_for_update=True)
                if operation and operation.status == "executing" and operation.attempt_id == attempt:
                    operation.status = "unknown"
                    operation.error = "unknown_result"
                    operation.finished_at = datetime.now(timezone.utc)
        except BaseException:
            logger.warning("Write outcome needs reconciliation operation=%s", identifier)
        raise

def create_app() -> FastAPI:
    shadow = None
    server = Server("paper-assistant-tools", version=CONTRACT_VERSION)

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        return [Tool(name=c.name, description=c.description,
                     inputSchema=c.args.model_json_schema(), outputSchema=c.result.model_json_schema(),
                     annotations=ToolAnnotations(readOnlyHint=c.read_only, destructiveHint=False,
                                                 idempotentHint=True, openWorldHint=c.name == "external_paper_search"),
                     _meta={"paper-assistant/policy": c.policy()}) for c in CONTRACTS.values()]

    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict[str, Any]) -> CallToolResult:
        claims: dict[str, Any] = {}
        meta: dict[str, Any] = {}
        try:
            request_context = server.request_context
            if request_context.request is None:
                raise ToolFailure("unauthorized", "Missing authenticated request")
            claims = request_context.request.state.mcp_claims
            meta = request_context.meta.model_dump() if request_context.meta else {}
            timeout = CONTRACTS[name].timeout if name in CONTRACTS else 10
            budget_ms = meta.get("timeout_budget_ms")
            if isinstance(budget_ms, (int, float)):
                timeout = min(timeout, max(.001, budget_ms / 1000))
            with call_scope(timeout):
                async with service_protection.protect("mcp:server", circuit=False,
                    buckets=[("mcp:global", "mcp:global"), ("mcp:user", f"mcp:user:{claims.get('user_id', '')}")]):
                    options = {"submit_graph_shadow": shadow.submit} if shadow is not None else {}
                    return result(await asyncio.wait_for(execute_tool(name, arguments, claims, meta, **options), timeout))
        except ToolFailure as exc:
            if exc.code not in {"forbidden", "unauthorized", "approval_required", "approval_expired", "unknown_tool", "operation_conflict"}:
                await record_failure(name, arguments, claims, meta, exc.code)
            detail = classify(exc)
            detail.operation_id = detail.operation_id or meta.get("operation_id")
            return result({"error": detail.model_dump(mode="json")}, error=True)
        except ValidationError as exc:
            return result({"error": validation_detail(exc).model_dump(mode="json")}, error=True)
        except ReliabilityError as exc:
            return result({"error": classify(exc).model_dump(mode="json")}, error=True)
        except ValueError:
            await record_failure(name, arguments, claims, meta, "not_found")
            return result({"error": {"code": "not_found", "message": "Requested business object is unavailable"}}, error=True)
        except TimeoutError:
            await record_failure(name, arguments, claims, meta, "timeout")
            return result({"error": {"code": "timeout", "message": "Tool execution timed out"}}, error=True)
        except Exception:
            logger.error("MCP tool execution failed tool=%s", name)
            await record_failure(name, arguments, claims, meta, "service_unavailable")
            return result({"error": {"code": "service_unavailable", "message": "Tool service is unavailable"}}, error=True)

    manager = StreamableHTTPSessionManager(server, json_response=True, stateless=True,
        security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=True,
            allowed_hosts=["mcp-tools:8001", "127.0.0.1:*", "localhost:*"], allowed_origins=[]))

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        nonlocal shadow
        secret()
        worker = None
        if settings.effective_graph_rag_mode == "shadow":
            from app.services.graph_shadow import GraphShadow

            shadow = GraphShadow()
            worker = asyncio.create_task(shadow.run(), name="graph-shadow")
        try:
            async with manager.run():
                yield
        finally:
            shadow = None
            if worker is not None:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            await close_db()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        if request.url.path.startswith("/health/"):
            return await call_next(request)
        try:
            authorization = request.headers.get("authorization", "")
            if not authorization.startswith("Bearer "):
                raise ToolFailure("unauthorized", "Internal authentication required")
            request.state.mcp_claims = verify_token(authorization[7:])
        except ToolFailure:
            return JSONResponse(status_code=401, content={"error": "Internal authentication required"})
        return await call_next(request)

    @app.get("/health/live")
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    async def ready():
        try:
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1 FROM " + settings.postgres_schema + ".tool_operations LIMIT 1"))
            await asyncio.to_thread(business.vector_store._client.get_collections)
            return {"status": "ok", "contract_version": CONTRACT_VERSION, "tools": len(CONTRACTS)}
        except Exception:
            return JSONResponse(status_code=503, content={"status": "unavailable"})

    @app.get("/internal/tool-operations/{identifier}")
    async def get_operation(identifier: str, request: Request):
        claims = request.state.mcp_claims
        async with session_scope() as session:
            try:
                run = await require_run(session, str(claims.get("run_id", "")), active=False)
            except ToolFailure:
                return JSONResponse(status_code=404, content={"error": "Operation not found"})
            operation = await session.get(ToolOperation, identifier)
            if (operation is None or operation.run_id != run.id or run.user_id != claims.get("user_id")
                    or operation.execution_id != claims.get("execution_id")):
                return JSONResponse(status_code=404, content={"error": "Operation not found"})
            return {"status": operation.status, "result": operation.result, "error": operation.error}

    async def handle_mcp(scope, receive, send):
        await manager.handle_request(scope, receive, send)

    app.mount("/mcp", handle_mcp)
    return app

app = create_app()
