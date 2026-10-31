"""Bounded real HTTP discovery and dependency readiness through both pools."""
import asyncio
import json

import httpx


async def main():
    async with httpx.AsyncClient(timeout=5) as client:
        for attempt in range(30):
            try:
                response = await client.get("http://gateway:8000/api/v2/health")
                response.raise_for_status()
                break
            except httpx.HTTPError:
                if attempt == 29:
                    raise
                await asyncio.sleep(1)
        for _ in range(6):
            (await client.get("http://gateway:8000/api/v2/health")).raise_for_status()
    from app.agent.mcp.client import MCPClientManager
    from app.mcp_tools.contracts import CONTRACTS, CONTRACT_VERSION
    for _ in range(6):
        assert set(await MCPClientManager().discover()) == set(CONTRACTS)
    print(json.dumps({"readiness": "passed", "mcp_discovery": "passed", "contract": CONTRACT_VERSION,
        "limits": "No model, sandbox, Run lifecycle or crash-recovery acceptance implied"}))


asyncio.run(main())
