"""Bounded business metadata for tool progress; never infer resource titles."""
from typing import Any


def tool_progress(name: str, arguments: dict[str, Any], output: dict[str, Any] | None = None) -> dict[str, Any]:
    actions = {
        "paper_search": "search", "search_chunks": "search", "external_paper_search": "search",
        "list_papers": "search", "paper_read": "read", "read_chunk": "read",
        "get_chunk_context": "read", "project_material_read": "read",
        "workspace_read_file": "read", "workspace_write_candidate": "candidate",
        "workspace_compile": "compile", "workspace_export": "export",
        "sandbox_execute": "execute", "postgres_graph_query": "graph",
    }
    output = output or {}
    resources: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    rows: list[dict[str, Any]] = []
    count = None
    for key in ("results", "papers", "chunks"):
        if isinstance(output.get(key), list):
            values = [row for row in output[key] if isinstance(row, dict)]
            if count is None:
                count = len(values)
            rows.extend(values)
    rows.extend(row for row in output.get("evidence", []) if isinstance(row, dict))
    for key in ("paper", "chunk", "candidate_version"):
        if isinstance(output.get(key), dict):
            rows.append(output[key])
    if output.get("filename"):
        rows.append({"id": output.get("material_id"), "title": output["filename"], "kind": "material"})
    for row in rows:
        metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        title = row.get("title") or row.get("paper_title") or metadata.get("title")
        identifier = row.get("paper_id") or row.get("material_id") or row.get("id")
        path = row.get("path")
        identity = (str(identifier or ""), str(path or title or ""))
        if identity in seen or not (identifier or title or path):
            continue
        seen.add(identity)
        resources.append({"id": identifier, "title": str(title)[:500] if title else None,
                          "path": path, "kind": row.get("kind") or ("paper" if row.get("paper_id") else "resource")})
        if len(resources) >= 50:
            break
    if not resources and arguments.get("path"):
        resources.append({"path": str(arguments["path"])[:300], "kind": "file"})
    return {"action": actions.get(name, "tool"), "resources": resources,
            **({"result_count": count} if count is not None else {})}
