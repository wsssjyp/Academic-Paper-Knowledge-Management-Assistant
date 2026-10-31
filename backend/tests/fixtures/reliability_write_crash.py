"""Subprocess-only fault injector against the caller's disposable test schema."""
import asyncio
import os
import sys
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker


async def main():
    schema, point = sys.argv[1:]
    if not schema.startswith("mcp_test_"):
        raise RuntimeError("Only an isolated MCP test schema is accepted")
    from app import db
    from app.models.orm import APP_SCHEMA
    from app.mcp_tools import server
    from app.mcp_tools.security import operation_id
    engine = create_async_engine(os.environ["TEST_MCP_POSTGRES_URL"],
        execution_options={"schema_translate_map": {APP_SCHEMA: schema}})
    factory = async_sessionmaker(engine, expire_on_commit=False)
    @asynccontextmanager
    async def scope():
        async with factory() as session, session.begin():
            yield session
    db.session_scope = server.session_scope = scope
    real_business = server.write_business
    async def business(*args):
        if point == "after_claim":
            os._exit(71)
        output = await real_business(*args)
        if point == "before_commit":
            os._exit(72)
        return output
    server.write_business = business
    await server.execute_tool("paper_relation_create", dict(relation_type="BELONGS_TO",
        source_type="Paper", source_id="p", target_type="Direction", target_id="d", reason="original"),
        dict(run_id="r", execution_id="r", user_id="u", allowed_tools=["paper_relation_create"]),
        dict(tool_call_id="c", operation_id=operation_id("r", "r", "c")))
    if point == "after_commit":
        os._exit(73)
    raise AssertionError("Expected a hard process exit")


asyncio.run(main())
