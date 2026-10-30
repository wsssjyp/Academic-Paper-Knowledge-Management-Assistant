"""Resumable MinerU ingestion; PyMuPDF is used only for PDF inspection/preflight."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import fitz
import httpx

from app.config import settings
from app.models.paper import ParsedPaper
from app.services.parser import compute_file_hash, extract_arxiv_id, extract_year


def inspect_pdf(path: Path) -> ParsedPaper:
    """Validate the original file without deriving searchable body content."""
    try:
        with fitz.open(path) as doc:
            if not doc.is_pdf or doc.is_encrypted or not len(doc):
                raise ValueError("PDF is encrypted, empty, or invalid")
            metadata = doc.metadata or {}
            first = doc[0].get_text()
    except Exception as exc:
        raise ValueError(f"Cannot open PDF: {exc}") from exc
    digest = compute_file_hash(path)
    return ParsedPaper(
        paper_id=digest, dedup_key=digest, file_hash=digest,
        title=metadata.get("title") or path.stem,
        authors=[metadata["author"]] if metadata.get("author") else [],
        arxiv_id=extract_arxiv_id(first), year=extract_year(first), filename=path.name,
    )


def _save(path: Path, value: dict) -> None:
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        import os
        os.fsync(stream.fileno())
    temporary.replace(path)


def _same_pdf(original: Path, candidate: Path) -> bool:
    try:
        with fitz.open(original) as before, fitz.open(candidate) as after:
            if len(before) != len(after) or after.is_encrypted:
                return False
            for left, right in zip(before, after, strict=True):
                if any(abs(a - b) > .1 for a, b in zip(left.rect, right.rect)):
                    return False
                text = "".join(left.get_text().split())
                if text and text != "".join(right.get_text().split()):
                    return False
            return candidate.stat().st_size < original.stat().st_size
    except Exception:
        return False


def _compress(path: Path, root: Path, state: dict, manifest: Path) -> Path:
    """Attempt at most once, preserving the attempt marker before spawning gs."""
    info = state.get("compression")
    output = root / "compressed.pdf"
    if info is not None:
        if info.get("accepted") and output.exists() and compute_file_hash(output) == info.get("output_hash"):
            return output
        return path
    executable = getattr(settings, "ghostscript_executable", "gs")
    args = [executable, "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite",
            "-dCompatibilityLevel=1.7", "-dDownsampleColorImages=true",
            "-dColorImageResolution=300", "-dColorImageDownsampleType=/Bicubic",
            "-dDownsampleGrayImages=true", "-dGrayImageResolution=300",
            "-dGrayImageDownsampleType=/Bicubic", "-dDownsampleMonoImages=true",
            "-dMonoImageResolution=600", f"-sOutputFile={output}", str(path.resolve())]
    info = state["compression"] = {"status": "attempted", "accepted": False, "args": args}
    _save(manifest, state)
    started = time.time()
    try:
        version = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=5, check=True)
        info["version"] = version.stdout.strip()
        subprocess.run(args, capture_output=True, timeout=getattr(settings, "ghostscript_timeout", 120), check=True)
        info["accepted"] = _same_pdf(path, output)
        if output.exists():
            info.update(output_hash=compute_file_hash(output), output_bytes=output.stat().st_size)
        info["status"] = "accepted" if info["accepted"] else "rejected"
    except (OSError, subprocess.SubprocessError) as exc:
        info.update(status="failed", error=type(exc).__name__)
    info["elapsed_seconds"] = time.time() - started
    _save(manifest, state)
    return output if info["accepted"] else path


def prepare_batches(path: Path, root: Path, state: dict, manifest: Path) -> None:
    """Create contiguous, ordered PDF batches bounded by both size and page count."""
    if state.get("batches"):
        for batch in state["batches"]:
            file = root / batch["filename"]
            if not file.exists() or compute_file_hash(file) != batch["input_hash"]:
                raise ValueError("Persisted parsing batch is missing or changed")
        return
    strategy = state["strategy"]
    max_bytes = getattr(settings, "mineru_max_bytes", 10_000_000)
    max_pages = getattr(settings, "mineru_max_pages", 20)
    source = path
    if strategy == "compress_then_split" and path.stat().st_size > max_bytes:
        source = _compress(path, root, state, manifest)
    elif strategy not in {"compress_then_split", "split_only"}:
        raise ValueError("Unsupported PDF preprocessing strategy")
    batches = []
    with fitz.open(source) as doc:
        if len(doc) <= max_pages and source.stat().st_size <= max_bytes:
            name = "batch-0000.pdf"
            shutil.copyfile(source, root / name)
            state["batches"] = [{"filename": name, "input_hash": compute_file_hash(source),
                                 "ordinal": 0, "start_page": 1, "end_page": len(doc),
                                 "is_ocr": any(not page.get_text().strip() for page in doc),
                                 "state": "prepared"}]
            _save(manifest, state)
            return
        start = 0
        while start < len(doc):
            end = min(start + max_pages, len(doc))
            while True:
                with fitz.open() as batch_doc:
                    batch_doc.insert_pdf(doc, from_page=start, to_page=end - 1)
                    data = batch_doc.tobytes(garbage=4, deflate=True)
                if len(data) <= max_bytes:
                    break
                if end - start == 1:
                    raise ValueError(f"PDF page {start + 1} exceeds MinerU single-request size limit")
                end = start + max(1, (end - start) // 2)
            name = f"batch-{len(batches):04d}.pdf"
            (root / name).write_bytes(data)
            batches.append({"filename": name, "input_hash": hashlib.sha256(data).hexdigest(),
                            "ordinal": len(batches), "start_page": start + 1, "end_page": end,
                            "is_ocr": any(not page.get_text().strip() for page in doc.pages(start, end)),
                            "state": "prepared"})
            start = end
    state["batches"] = batches
    _save(manifest, state)


def _trusted_url(url: str) -> str:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443):
        raise ValueError("Invalid MinerU artifact URL")
    if host != "mineru.oss-cn-shanghai.aliyuncs.com" and not any(
        host == suffix or host.endswith("." + suffix) for suffix in ("mineru.net", "openxlab.org.cn")
    ):
        raise ValueError("Untrusted MinerU artifact host")
    return url


def _retry_delay(value: str | None, attempt: int) -> float:
    if value:
        try:
            return max(0, float(value))
        except ValueError:
            try:
                return max(0, parsedate_to_datetime(value).timestamp() - time.time())
            except (TypeError, ValueError):
                pass
    return 2 ** attempt


async def _request(client: httpx.AsyncClient, method: str, url: str, *, deadline: float, retry: bool = False, **kwargs) -> httpx.Response:
    """Only safe queries/downloads are retried; redirect hosts are revalidated."""
    for attempt in range(4 if retry else 1):
        if time.time() >= deadline:
            raise TimeoutError("MinerU batch deadline exceeded")
        try:
            current = url
            for _ in range(6):
                response = await client.request(method, _trusted_url(current), timeout=min(60, max(.01, deadline - time.time())), **kwargs)
                if response.is_redirect:
                    if method != "GET":
                        raise ValueError("Unexpected redirect for MinerU mutation")
                    current = urljoin(current, response.headers["location"])
                    continue
                break
            else:
                raise ValueError("Too many MinerU artifact redirects")
            response.raise_for_status()
            return response
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            temporary = not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code in (408, 429, 500, 502, 503, 504)
            if not retry or not temporary or attempt == 3:
                raise
            delay = _retry_delay(exc.response.headers.get("Retry-After") if isinstance(exc, httpx.HTTPStatusError) else None, attempt)
            if time.time() + delay >= deadline:
                raise TimeoutError("MinerU retry exceeds batch deadline") from exc
            await asyncio.sleep(delay)
    raise AssertionError("unreachable")


def _api_data(response: httpx.Response) -> dict:
    value = response.json()
    if value.get("code") != 0 or not isinstance(value.get("data"), dict):
        raise ValueError("MinerU API returned an unsuccessful result")
    return value["data"]


async def _assets(markdown: str, base: str, root: Path, paper_id: str, client: httpx.AsyncClient, deadline: float, state: dict, manifest: Path) -> str:
    from markdown_it import MarkdownIt
    tokens = MarkdownIt("commonmark").parse(markdown)
    replacements: dict[str, str] = {}
    images = [child for token in tokens for child in (token.children or []) if child.type == "image"]
    assets = state.setdefault("assets", {})
    for image in images:
        source = image.attrGet("src") or ""
        if source in replacements:
            continue
        url = _trusted_url(urljoin(base, source))
        asset_id = hashlib.sha256(url.encode()).hexdigest()
        previous = assets.get(asset_id)
        asset_path = root / "assets" / previous["filename"] if previous else None
        if previous and asset_path.exists() and compute_file_hash(asset_path) == previous.get("hash"):
            name = previous["filename"]
        else:
            response = await _request(client, "GET", url, deadline=deadline, retry=True)
            mime = response.headers.get("content-type", "").split(";")[0].strip()
            extension = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}.get(mime)
            if extension is None:
                raise ValueError("MinerU image has an unsupported content type")
            name = asset_id + extension
            folder = root / "assets"
            folder.mkdir(exist_ok=True)
            (folder / name).write_bytes(response.content)
            assets[asset_id] = {"filename": name, "mime_type": mime, "hash": hashlib.sha256(response.content).hexdigest()}
            _save(manifest, state)
        replacements[source] = f"/api/v2/papers/{paper_id}/assets/{name}"
    # Only destinations of AST-confirmed image references are rewritten.
    for source, local in replacements.items():
        markdown = re.sub(r"(\]\(\s*<?)" + re.escape(source) + r"(?=>|\s|\))", lambda match: match[1] + local, markdown)
        markdown = re.sub(r"(\]:\s*)<?" + re.escape(source) + r">?(?=\s|$)", lambda match: match[1] + local, markdown)
    return markdown


_parse_semaphore = asyncio.Semaphore(getattr(settings, "mineru_concurrency", 1))


def _assets_intact(state: dict, root: Path) -> bool:
    return all((root / "assets" / item["filename"]).is_file()
               and compute_file_hash(root / "assets" / item["filename"]) == item.get("hash")
               for item in state.get("assets", {}).values())


def _merge_markdown_batches(batches: list[str]) -> str:
    """Continue the section tree, removing only an identical leading boundary heading."""
    from markdown_it import MarkdownIt
    parser = MarkdownIt("commonmark")
    merged: list[str] = []
    last_heading: tuple[str, str] | None = None
    for markdown in batches:
        lines = markdown.splitlines(keepends=True)
        tokens = parser.parse(markdown)
        headings = [token for token in tokens if token.type == "heading_open" and token.map]
        if headings:
            first = headings[0]
            start, end = first.map
            first_source = "".join(lines[start:end]).rstrip("\r\n")
            if not "".join(lines[:start]).strip() and last_heading == (first.tag, first_source):
                markdown = "".join(lines[end:])
            last = headings[-1]
            last_heading = (last.tag, "".join(lines[last.map[0]:last.map[1]]).rstrip("\r\n"))
        merged.append(markdown)
    return "\n\n".join(merged)


async def parse_document(path: Path) -> ParsedPaper:
    """Resume known tasks and downloaded batches; never resubmit an unknown POST."""
    async with _parse_semaphore:
        paper = await asyncio.to_thread(inspect_pdf, path)
        root = settings.upload_path / "parsed" / paper.paper_id
        root.mkdir(parents=True, exist_ok=True)
        manifest = root / "manifest.json"
        state = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {
            "version": 1, "original_hash": paper.file_hash, "original_bytes": path.stat().st_size,
            "strategy": getattr(settings, "pdf_preprocess_strategy", "compress_then_split"),
        }
        if state.get("original_hash") != paper.file_hash:
            raise ValueError("Parsing manifest does not match the original PDF")
        await asyncio.to_thread(prepare_batches, path, root, state, manifest)
        outputs = []
        api = getattr(settings, "mineru_base_url", "https://mineru.net").rstrip("/")
        async with httpx.AsyncClient(follow_redirects=False) as client:
            for batch in state["batches"]:
                output = root / f"batch-{batch['ordinal']:04d}.md"
                if batch.get("state") == "done" and output.exists() and _assets_intact(state, root):
                    text = output.read_text(encoding="utf-8")
                    if hashlib.sha256(text.encode()).hexdigest() != batch.get("markdown_hash"):
                        raise ValueError("Persisted Markdown has changed")
                    outputs.append(text)
                    continue
                batch.setdefault("deadline", time.time() + getattr(settings, "mineru_batch_timeout", 900))
                deadline = batch["deadline"]
                if batch.get("state") == "submission_unknown" and not batch.get("task_id"):
                    raise ValueError("MinerU submission outcome unknown; manual reconciliation required")
                try:
                    if not batch.get("task_id"):
                        batch.update(state="submission_unknown", parameters={
                            "file_name": batch["filename"], "language": getattr(settings, "mineru_language", "ch"),
                            "enable_table": True, "enable_formula": True, "is_ocr": batch["is_ocr"],
                        })
                        _save(manifest, state)
                        data = _api_data(await _request(client, "POST", api + "/api/v1/agent/parse/file", deadline=deadline, json=batch["parameters"]))
                        batch.update(task_id=data["task_id"], file_url=data["file_url"], state="waiting-file")
                        _save(manifest, state)
                    while True:
                        data = _api_data(await _request(client, "GET", api + "/api/v1/agent/parse/" + batch["task_id"], deadline=deadline, retry=True))
                        batch["remote_state"] = data.get("state")
                        _save(manifest, state)
                        if data.get("state") == "waiting-file":
                            if not batch.get("file_url"):
                                raise ValueError("MinerU task awaits file but its upload URL is missing")
                            await _request(client, "PUT", batch["file_url"], deadline=deadline,
                                           content=(root / batch["filename"]).read_bytes())
                            batch["state"] = "uploaded"
                            _save(manifest, state)
                        if data.get("state") == "failed":
                            raise ValueError(f"MinerU parsing failed: {data.get('err_msg', 'unknown error')}")
                        if data.get("state") == "done":
                            url = data.get("markdown_url")
                            if not url:
                                raise ValueError("MinerU completed without Markdown artifact")
                            response = await _request(client, "GET", url, deadline=deadline, retry=True)
                            markdown = response.text
                            if not markdown.strip():
                                raise ValueError("MinerU returned empty Markdown")
                            (root / f"batch-{batch['ordinal']:04d}.raw.md").write_text(markdown, encoding="utf-8")
                            markdown = await _assets(markdown, url, root, paper.paper_id, client, deadline, state, manifest)
                            output.write_text(markdown, encoding="utf-8")
                            batch.update(state="done", markdown_url=url, markdown_hash=hashlib.sha256(markdown.encode()).hexdigest())
                            _save(manifest, state)
                            outputs.append(markdown)
                            break
                        if data.get("state") not in {"waiting-file", "uploading", "pending", "running"}:
                            raise ValueError("Unknown MinerU task state")
                        delay = getattr(settings, "mineru_poll_interval", 3)
                        if time.time() + delay >= deadline:
                            raise TimeoutError("MinerU batch deadline exceeded")
                        await asyncio.sleep(delay)
                except Exception as exc:
                    batch["last_error"] = {"type": type(exc).__name__, "at": datetime.now(timezone.utc).isoformat()}
                    _save(manifest, state)
                    raise
        paper.full_text = _merge_markdown_batches(outputs)
        return paper
