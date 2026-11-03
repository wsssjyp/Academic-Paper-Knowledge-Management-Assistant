"""Capability lookup is provider-scoped, never inferred from a model name."""
import json
import math
import httpx
from app.config import settings

async def resolve(model: str) -> dict:
    base = (settings.chat_base_url or "https://api.openai.com/v1").rstrip("/")
    configured = json.loads(settings.model_capabilities_json)
    value = configured.get(base, {}).get(model)
    source = "server_configuration"
    if value is None:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(base + "/models", headers={"Authorization": "Bearer " + (settings.resolved_chat_api_key or "")})
            response.raise_for_status()
            value = next((m for m in response.json().get("data", []) if m.get("id") == model), {})
        source = "provider_metadata"
    window, maximum = value.get("context_window"), value.get("max_output_tokens")
    if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0 for v in (window, maximum)):
        raise ValueError("model_capabilities_required: configure context_window and max_output_tokens for " + model)
    output = min(settings.context_output_reserve, maximum)
    margin = max(2048, math.ceil(window * .05))
    if window <= output + margin:
        raise ValueError("Model window cannot fit output reserve and safety margin")
    return {"model": model, "provider": base, "context_window": window, "max_output_tokens": maximum,
        "output_reserve": output, "safety_margin": margin, "input_budget": window-output-margin,
        "pricing": value.get("pricing"), "source": source, "tokenizer": value.get("tokenizer"), "estimated": not bool(value.get("tokenizer"))}

async def snapshot(budget=None):
    answer = await resolve(settings.chat_model)
    router_name = settings.intent_router_model or settings.chat_model
    router = answer if router_name == settings.chat_model else await resolve(router_name)
    limits = {"max_tokens": settings.agent_max_tokens if "agent_max_tokens" in settings.model_fields_set else None,
        "max_cost": settings.agent_max_cost if "agent_max_cost" in settings.model_fields_set else None,
        "max_time_ms": settings.model_budget_max_time_ms, "max_iterations": settings.model_budget_max_iterations,
        "max_tool_calls": settings.model_budget_max_tool_calls}
    limits.update(budget or {})
    if limits.get("max_cost") is not None:
        for capability in (answer, router):
            price = capability.get("pricing") or {}
            if not price.get("source") or any(isinstance(price.get(key), bool) or not isinstance(price.get(key), (int, float)) or price[key] < 0 or not math.isfinite(price[key]) for key in ("input_per_million", "output_per_million")):
                raise ValueError("A monetary hard limit requires configured verified pricing; cost is unknown")
    return {"version": "model-budget-v1", "models": {"answer": answer, "summary": answer, "router": router}, "limits": limits}
