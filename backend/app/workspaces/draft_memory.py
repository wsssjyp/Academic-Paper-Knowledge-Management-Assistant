"""Read-only, revision-pinned thesis memory. Never execute TeX or touch disk."""
from __future__ import annotations

import hashlib
import json
import posixpath
import re
from collections import Counter

from sqlalchemy import select

from app.mcp_tools.contracts import ToolFailure
from app.models.workspace import WorkspaceProject, WorkspaceDraft, WorkspaceDraftRevision, WorkspaceVersion

MEMORY_FORMAT = "chapter-notes-v1"
STATUSES = ("未开始", "提纲", "初稿", "修改中", "待核对", "待复核", "已确认")
COMMAND = re.compile(r"\\(chapter|section|subsection|subsubsection|input|include|label)\*?\s*")
LEVELS = {"chapter": 0, "section": 1, "subsection": 2, "subsubsection": 3}


def sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def masked_tex(source):
    """Keep offsets while ignoring comments and common literal environments."""
    source = re.sub(r"\\begin\{(verbatim\*?|lstlisting|minted|comment)\}.*?\\end\{\1\}",
        lambda m: re.sub(r"[^\n]", " ", m[0]), source, flags=re.S)
    return re.sub(r"(?<!\\)%[^\n]*", lambda m: " " * len(m[0]), source)


def group(source, offset, opening="{", closing="}"):
    if offset >= len(source) or source[offset] != opening:
        return None, offset
    depth = 0
    for end in range(offset, len(source)):
        if end and source[end - 1] == "\\":
            continue
        if source[end] == opening:
            depth += 1
        elif source[end] == closing:
            depth -= 1
            if not depth:
                return source[offset + 1:end], end + 1
    return None, offset


def outline(files, main_file, assets=None):
    """Resolve static input/include commands and return metadata, not body text.

    Custom macros/dynamic paths are diagnostics, never silently evaluated.
    The ranges identify exact original file slices for governed reads.
    """
    assets = assets or {}
    warnings, events, visited = [], [], set()
    total = 0

    def expand(path, stack=()):
        nonlocal total
        if total > 8_000_000 or len(events) > 20_000:
            return
        if path in stack or len(stack) >= 24:
            warnings.append(f"循环或过深的文件引用：{path}")
            return
        if path not in files:
            warnings.append(f"缺少引用文件：{path}")
            return
        visited.add(path)
        source = files[path]
        clean = masked_tex(source)
        offset = 0
        for match in COMMAND.finditer(clean):
            if match.start() < offset:
                continue
            value_start = match.end()
            if value_start < len(clean) and clean[value_start] == "[":
                _, value_start = group(clean, value_start, "[", "]")
                while value_start < len(clean) and clean[value_start].isspace():
                    value_start += 1
            value, end = group(clean, value_start)
            if value is None:
                warnings.append(f"未解析的动态或非标准命令：{path}:{source.count(chr(10), 0, match.start()) + 1}")
                continue
            if match.start() > offset:
                events.append(("text", path, offset, match.start(), clean[offset:match.start()]))
                total += match.start() - offset
            command = match[1]
            if command in {"input", "include"}:
                target = value.strip()
                if not target or re.search(r"[\\{}#$]", target) or target.startswith("/"):
                    warnings.append(f"未解析的文件引用：{path}:{value[:100]}")
                else:
                    if not posixpath.splitext(target)[1]:
                        target += ".tex"
                    candidates = [posixpath.normpath(posixpath.join(posixpath.dirname(path), target)), target]
                    target = next((p for p in candidates if p in files), candidates[0])
                    if target.startswith("../") or target == "..":
                        warnings.append("文件引用超出项目")
                    else:
                        expand(target, (*stack, path))
            else:
                events.append((command, path, match.start(), end, value.strip()))
            offset = end
            if total > 8_000_000 or len(events) > 20_000:
                warnings.append("章节索引达到容量限制，请按文件读取正文")
                break
        if offset < len(source):
            events.append(("text", path, offset, len(source), clean[offset:]))
            total += len(source) - offset

    if main_file:
        expand(main_file)
    else:
        warnings.append("尚未设置草稿主文件")
    headings = [e for e in events if e[0] in LEVELS]
    level = min((LEVELS[e[0]] for e in headings), default=0)
    chapters, current, seen = [], None, Counter()
    preamble = ""
    for command, path, start, end, value in events:
        if command in LEVELS and LEVELS[command] == level:
            if len(chapters) >= 200:
                warnings.append("最多索引 200 个章节；其余内容可按文件读取")
                break
            title = re.sub(r"\s+", " ", value)[:200]
            seen[(path, title)] += 1
            current = {"id": sha(f"{path}:{command}:{title}:{seen[(path, title)]}")[:24],
                "title": title or "未命名章节", "path": path,
                "line": files[path].count("\n", 0, start) + 1, "level": level,
                "ranges": [], "subsections": [], "_body": "", "_preamble": preamble}
            chapters.append(current)
        elif command in LEVELS and current:
            current["subsections"].append(value[:160])
        elif command == "label" and current and not current.get("label"):
            current["label"] = value[:200]
            current["id"] = sha(f"label:{value}")[:24]
        if current:
            current["ranges"].append({"path": path, "start": start, "end": end})
            if command == "text":
                current["_body"] += value
        elif command == "text":
            preamble += value
    if not chapters and main_file in files:
        source = masked_tex(files[main_file])
        chapters = [{"id": sha(f"file:{main_file}")[:24], "title": "正文（尚未识别章节）", "path": main_file,
            "line": 1, "level": 0, "ranges": [{"path": main_file, "start": 0, "end": len(source)}],
            "subsections": [], "_body": source, "_preamble": ""}]
    for chapter in chapters:
        body = chapter.pop("_body")
        context = chapter.pop("_preamble") + body
        dependencies = {path: asset.get("sha256", "") for path, asset in assets.items()
            if path in context or posixpath.basename(path) in context or posixpath.splitext(posixpath.basename(path))[0] in context}
        dependencies.update({path: sha(text) for path, text in files.items()
            if path not in visited and (path in context or posixpath.basename(path) in context
                or posixpath.splitext(posixpath.basename(path))[0] in context)})
        if re.search(r'\\cite\w*', body):
            dependencies.update({path: sha(text) for path, text in files.items() if path.endswith('.bib')})
        chapter["body_hash"] = sha(body)
        chapter["source_hash"] = sha(json.dumps([body, chapter["subsections"], dependencies], ensure_ascii=False, sort_keys=True))
        plain = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^]]*\])?", "", body)
        plain = re.sub(r"[{}\s]", "", plain)
        chapter["characters"] = len(plain)
        # Record counts rather than copying TODO lines from thesis body into notes.
        chapter["todo_count"] = len(re.findall(r"TODO|待补充|待完善|待核对|占位", body, re.I))
        chapter["suggested_status"] = "提纲" if len(plain) < 80 or chapter["todo_count"] else "初稿"
    # Repeated labels cannot alias separate chapter progress records.
    counts = Counter(c["id"] for c in chapters)
    for i, chapter in enumerate(chapters):
        if counts[chapter["id"]] > 1:
            warnings.append(f"章节标识重复：{chapter['title']}")
            chapter["id"] = sha(f"{chapter['id']}:{chapter['path']}:{i}")[:24]
    clean_main = masked_tex(files.get(main_file, ""))
    structure = all(re.search(pattern, clean_main) for pattern in (
        r"\\documentclass\s*(?:\[[^]]*\])?\s*\{", r"\\begin\s*\{document\}", r"\\end\s*\{document\}"))
    return {"format": MEMORY_FORMAT, "main_file": main_file, "chapters": chapters,
        "files": sorted(visited), "text_files": sorted(files), "warnings": list(dict.fromkeys(warnings))[:50],
        "has_document_structure": structure, "compilation_checked": False}


async def load_draft(session, user_id, project_id, revision=None):
    project = await session.get(WorkspaceProject, project_id)
    if project is None or project.user_id != user_id:
        raise ToolFailure("forbidden", "Draft is outside the owned project")
    if revision is None:
        head = await session.get(WorkspaceDraft, project_id)
        if head:
            revision = head.revision
        else:
            version = await session.get(WorkspaceVersion, project.current_version_id)
            if version is None:
                raise ToolFailure("not_found", "Draft and formal metadata unavailable")
            return {"revision": None, "base_version_id": version.id, "main_file": version.main_file or
                ("main.tex" if "main.tex" in version.files else None), "files": version.files, "assets": version.assets or {}}
    row = await session.scalar(select(WorkspaceDraftRevision).where(
        WorkspaceDraftRevision.project_id == project_id, WorkspaceDraftRevision.revision == revision))
    if row is None:
        raise ToolFailure("not_found", "Pinned draft revision unavailable")
    return {"revision": row.revision, "base_version_id": row.base_version_id,
        "main_file": row.main_file, "files": row.files, "assets": row.assets or {}}


async def read_run_draft(session, run, args):
    project_id = run.input_json.get("project_id")
    revision = run.input_json.get("draft_revision")
    if not project_id or revision is None:
        raise ToolFailure("forbidden", "Run has no pinned project draft")
    draft = await load_draft(session, run.user_id, project_id, revision)
    metadata = {"project_id": project_id, "draft_revision": revision,
        "base_version_id": draft["base_version_id"], "main_file": draft["main_file"], "reference_data": True}
    if args.path is None:
        indexed = outline(draft["files"], draft["main_file"], draft["assets"])
        # Paginate directories as well; a large thesis must fit tool budgets.
        chapters = indexed.pop("chapters")
        page = chapters[args.cursor:args.cursor + 20]
        return {**metadata, "outline": {**indexed, "chapters": page},
            "next_cursor": args.cursor + len(page) if args.cursor + len(page) < len(chapters) else None, "evidence": []}
    from app.workspaces.service import safe_path
    try:
        safe_path(args.path)
    except Exception:
        raise ToolFailure("forbidden", "Invalid relative draft path") from None
    source = draft["files"].get(args.path)
    if source is None:
        raise ToolFailure("not_found", "Text file not in pinned draft")
    if args.cursor > len(source):
        raise ToolFailure("invalid_cursor", "Cursor exceeds text length")
    snippet = source[args.cursor:args.cursor + args.max_chars]
    end = args.cursor + len(snippet)
    evidence = {"id": f"draft:{project_id}:{revision}:{args.path}:{args.cursor}",
        "snippet": snippet, "source_type": "project_draft", "metadata": {**metadata,
            "path": args.path, "sha256": sha(source), "location": {"offset": args.cursor,
                "line": source.count('\n', 0, args.cursor) + 1}}}
    return {**metadata, "path": args.path, "next_cursor": end if end < len(source) else None, "evidence": [evidence]}
