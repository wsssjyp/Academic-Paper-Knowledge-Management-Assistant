"""Internal service credentials; not an end-user OAuth implementation."""
import base64
import binascii
import hashlib
import hmac
import json
import time
from typing import Any
from uuid import NAMESPACE_URL, uuid5
from app.config import settings
from app.mcp_tools.contracts import ToolFailure

def canonical(arguments: dict[str, Any]) -> str:
    return json.dumps(arguments, sort_keys=True, ensure_ascii=False, separators=(",", ":"))

def argument_hash(arguments: dict[str, Any]) -> str:
    return hashlib.sha256(canonical(arguments).encode()).hexdigest()

def operation_id(root_run_id: str, execution_id: str, call_id: str) -> str:
    if not root_run_id or not execution_id or not call_id:
        raise ToolFailure("invalid_context", "Missing execution context")
    return str(uuid5(NAMESPACE_URL, canonical({"run": root_run_id, "execution": execution_id, "call": call_id})))

def secret() -> bytes:
    value = settings.mcp_internal_secret
    if not value or len(value) < 32:
        raise MCPConfigurationError("MCP_INTERNAL_SECRET must contain at least 32 characters")
    return value.encode()

class MCPConfigurationError(RuntimeError):
    pass

def issue_token(claims: dict[str, Any]) -> str:
    payload = {**claims, "aud": "paper-assistant-tools", "exp": int(time.time()) + 300}
    body = base64.urlsafe_b64encode(canonical(payload).encode()).decode().rstrip("=")
    signature = hmac.new(secret(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{signature}"

def verify_token(token: str) -> dict[str, Any]:
    try:
        body, signature = token.split(".", 1)
        expected = hmac.new(secret(), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError()
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if not isinstance(claims, dict):
            raise ValueError()
        if claims.get("aud") != "paper-assistant-tools" or claims.get("exp", 0) <= time.time():
            raise ValueError()
        return claims
    except (ValueError, TypeError, KeyError, binascii.Error, UnicodeError):
        raise ToolFailure("unauthorized", "Invalid or expired internal credential") from None
