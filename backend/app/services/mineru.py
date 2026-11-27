"""Resumable MinerU ingestion; PyMuPDF is used only for PDF inspection/preflight."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import subprocess
import time
import codecs
import os
from uuid import uuid4
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import fitz
import httpx

from app.config import settings
from app.models.paper import ParsedPaper
from app.services.parser import compute_file_hash, extract_arxiv_id, extract_year

logger = logging.getLogger(__name__)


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
    size = 0
    try:
        with temporary.open("wb") as stream:
            for fragment in json.JSONEncoder(ensure_ascii=False, indent=2).iterencode(value):
                data = fragment.encode('utf-8')
                size += len(data)
                if size > 4 * 1024**2:
                    raise ValueError('Parser manifest quota exceeded')
                stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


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


def prepare_batches(path: Path, root: Path, state: dict, manifest: Path, limits=None) -> None:
    """Create contiguous, ordered PDF batches bounded by both size and page count."""
    max_bytes = limits.batch_pdf_bytes if limits else getattr(settings, "mineru_max_bytes", 10_000_000)
    max_pages = limits.batch_pdf_pages if limits else getattr(settings, "mineru_max_pages", 20)
    if state.get("batches"):
        if len(state['batches']) > (limits.max_batches if limits else getattr(settings, 'parser_max_batches', 1024)):
            raise ValueError('Persisted parsing batch count exceeds limit')
        with fitz.open(path) as original:
            page_count = len(original)
        if page_count > (limits.max_pages if limits else getattr(settings, 'parser_max_pages', 5000)):
            raise ValueError('PDF exceeds configured page count')
        next_page = 1
        for ordinal, batch in enumerate(state["batches"]):
            if (batch.get('ordinal') != ordinal or batch.get('start_page') != next_page
                    or not next_page <= batch.get('end_page', 0) <= min(page_count, next_page + max_pages - 1)):
                raise ValueError('Persisted parsing page ranges are not contiguous or exceed limits')
            if Path(batch['filename']).name != batch['filename']:
                raise ValueError('Invalid persisted batch path')
            file = root / batch["filename"]
            if not file.exists() or file.stat().st_size > max_bytes or compute_file_hash(file) != batch["input_hash"]:
                raise ValueError("Persisted parsing batch is missing or changed")
            next_page = batch['end_page'] + 1
        if next_page != page_count + 1:
            raise ValueError('Persisted parsing batches do not cover every page')
        return
    strategy = state["strategy"]
    source = path
    if strategy == "compress_then_split" and path.stat().st_size > max_bytes:
        source = _compress(path, root, state, manifest)
    elif strategy not in {"compress_then_split", "split_only"}:
        raise ValueError("Unsupported PDF preprocessing strategy")
    batches = []
    with fitz.open(source) as doc:
        if len(doc) > (limits.max_pages if limits else getattr(settings, "parser_max_pages", 5000)):
            raise ValueError("PDF exceeds configured page count")
        if len(doc) <= max_pages and source.stat().st_size <= max_bytes:
            name = "batch-0000.pdf"
            shutil.copyfile(source, root / name)
            state["batches"] = [{"filename": name, "input_hash": compute_file_hash(source),
                                 "ordinal": 0, "start_page": 1, "end_page": len(doc),
                                 "is_ocr": any(not page.get_text().strip() for page in doc),
                                 "state": "prepared"}]
            _save(manifest, state)
            _check_workspace(root, path, limits.workspace_bytes if limits else getattr(settings, 'parser_workspace_bytes', 8 * 1024**3))
            return
        start = 0
        while start < len(doc):
            if len(batches) >= (limits.max_batches if limits else getattr(settings, "parser_max_batches", 1024)):
                raise ValueError("PDF exceeds configured batch count")
            end = min(start + max_pages, len(doc))
            while True:
                with fitz.open() as batch_doc:
                    batch_doc.insert_pdf(doc, from_page=start, to_page=end - 1)
                    candidate = root / "candidate.pdf"
                    candidate.unlink(missing_ok=True)
                    batch_doc.save(candidate, garbage=4, deflate=True)
                if candidate.stat().st_size <= max_bytes:
                    break
                if end - start == 1:
                    raise ValueError(f"PDF page {start + 1} exceeds MinerU single-request size limit")
                end = start + max(1, (end - start) // 2)
            name = f"batch-{len(batches):04d}.pdf"
            candidate.replace(root / name)
            _check_workspace(root, path, limits.workspace_bytes if limits else getattr(settings, 'parser_workspace_bytes', 8 * 1024**3))
            batches.append({"filename": name, "input_hash": compute_file_hash(root / name),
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


def _check_workspace(root, source, maximum):
    size = source.stat().st_size if source and source.is_file() and not source.is_relative_to(root) else 0
    for file in root.rglob('*'):
        if file.is_symlink():
            raise ValueError('Symlink in parser workspace')
        if file.is_file():
            size += file.stat().st_size
            if size > maximum:
                raise ValueError('Parser workspace quota exceeded')
    return size


@asynccontextmanager
async def _remote_slot(resources, owner, limits, deadline, batch, persist):
    while True:
        manager = resources.capacity('remote', owner, limits)
        try:
            handle = await manager.__aenter__()
            break
        except Exception as exc:
            if getattr(exc, 'status_code', None) != 429:
                raise
            delay = max(1, getattr(exc, 'retry_after', 1))
            batch['next_at'] = time.time() + delay
            await persist(batch)
            if batch['next_at'] >= deadline:
                raise TimeoutError('MinerU capacity wait exceeds deadline') from exc
            await asyncio.sleep(delay)
    try:
        yield handle
    except BaseException as exc:
        if not await manager.__aexit__(type(exc), exc, exc.__traceback__):
            raise
    else:
        await manager.__aexit__(None, None, None)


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


async def _request(client: httpx.AsyncClient, method: str, url: str, *, deadline: float, retry: bool = False,
                   before_attempt=None, on_retry=None, **kwargs) -> httpx.Response:
    """Only safe queries/downloads are retried; redirect hosts are revalidated."""
    for attempt in range(4 if retry else 1):
        if time.time() >= deadline:
            raise TimeoutError("MinerU batch deadline exceeded")
        if before_attempt is not None:
            await before_attempt()
        try:
            current = url
            for _ in range(6):
                async with client.stream(method, _trusted_url(current), timeout=min(60, max(.01, deadline - time.time())), **kwargs) as streamed:
                    body = bytearray()
                    async for chunk in streamed.aiter_bytes(64 * 1024):
                        if len(body) + len(chunk) > 1024 * 1024:
                            raise ValueError('MinerU API response quota exceeded')
                        body.extend(chunk)
                    response = httpx.Response(streamed.status_code, headers=streamed.headers,
                        content=bytes(body), request=streamed.request, extensions=streamed.extensions)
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
            if on_retry is not None:
                await on_retry(delay)
            logger.warning('MinerU request retry method=%s attempt=%s delay=%s status_code=%s',
                method, attempt + 1, delay, exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None)
            await asyncio.sleep(delay)
    raise AssertionError("unreachable")


def _api_data(response: httpx.Response) -> dict:
    value = response.json()
    if value.get("code") != 0 or not isinstance(value.get("data"), dict):
        raise ValueError("MinerU API returned an unsuccessful result")
    return value["data"]


async def _assets(markdown: str, base: str, root: Path, paper_id: str, client: httpx.AsyncClient, deadline: float, state: dict, manifest: Path, *, limits=None, lock=None, budget=None) -> str:
    from markdown_it import MarkdownIt
    tokens = MarkdownIt("commonmark").parse(markdown)
    replacements: dict[str, str] = {}
    assets = state.setdefault("assets", {})
    for token in tokens:
        for image in token.children or []:
            if image.type != "image":
                continue
            source = image.attrGet("src") or ""
            if source in replacements:
                continue
            url = _trusted_url(urljoin(base, source))
            asset_id = hashlib.sha256(url.encode()).hexdigest()
            async with lock or asyncio.Lock():
                previous = assets.get(asset_id)
                asset_path = root / "assets" / previous["filename"] if previous else None
                if previous and asset_path.is_file() and compute_file_hash(asset_path) == previous.get("hash"):
                    name = previous["filename"]
                else:
                    folder = root / "assets"
                    folder.mkdir(exist_ok=True)
                    temporary = folder / (asset_id + ".download")
                    # Replacement releases the old logical allocation. Missing files
                    # still have recorded sizes and must remain repairable.
                    total = sum(int(item['bytes']) if 'bytes' in item else
                        ((folder / item['filename']).stat().st_size if (folder / item['filename']).is_file() else 0)
                        for key, item in assets.items() if key != asset_id)
                    remaining = (limits.images_bytes if limits else 2 * 1024**3) - total
                    maximum = min(limits.image_bytes if limits else 32 * 1024 * 1024, remaining)
                    if maximum <= 0:
                        raise ValueError('Parser image quota exceeded')
                    mime, digest, size = await _download(client, url, temporary, deadline, maximum, budget=budget)
                    extension = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}.get(mime)
                    if extension is None:
                        temporary.unlink(missing_ok=True)
                        raise ValueError("MinerU image has an unsupported content type")
                    if total + size > (limits.images_bytes if limits else 2 * 1024**3):
                        temporary.unlink(missing_ok=True)
                        raise ValueError("Parser image quota exceeded")
                    name = asset_id + extension
                    temporary.replace(folder / name)
                    if asset_path is not None and asset_path != folder / name:
                        asset_path.unlink(missing_ok=True)
                    assets[asset_id] = {"filename": name, "mime_type": mime, "hash": digest, "bytes": size}
                    _save(manifest, state)
            replacements[source] = f"/api/v2/papers/{paper_id}/assets/{name}"
    for source, local in replacements.items():
        markdown = re.sub(r"(\]\(\s*<?)" + re.escape(source) + r"(?=>|\s|\))", lambda match: match[1] + local, markdown)
        markdown = re.sub(r"(\]:\s*)<?" + re.escape(source) + r">?(?=\s|$)", lambda match: match[1] + local, markdown)
    return markdown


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


async def _download(client, url, target, deadline, maximum, *, markdown=False, budget=None):
    """Stream a bounded response to an atomic file; only safe GETs are retried."""
    for attempt in range(4):
        part = target.with_name(target.name + '.' + uuid4().hex + '.part')
        try:
            current = url
            for redirect in range(6):
                async with client.stream('GET', _trusted_url(current), timeout=min(60, max(.01, deadline-time.time()))) as response:
                    if response.is_redirect:
                        current = urljoin(current, response.headers['location'])
                        continue
                    response.raise_for_status()
                    mime = response.headers.get('content-type', '').split(';')[0].strip().lower()
                    if markdown and mime not in {'text/plain', 'text/markdown', 'text/x-markdown', 'application/octet-stream', ''}:
                        raise ValueError('MinerU Markdown has unsupported content type')
                    decoder = codecs.getincrementaldecoder('utf-8')('replace') if markdown else None
                    digest, size = hashlib.sha256(), 0
                    with part.open('wb') as handle:
                        async for data in response.aiter_bytes(chunk_size=1024*1024):
                            if time.time() >= deadline:
                                raise TimeoutError('MinerU download deadline exceeded')
                            data = decoder.decode(data).encode('utf-8') if decoder else data
                            size += len(data)
                            if size > maximum:
                                raise ValueError('Parser artifact quota exceeded')
                            digest.update(data)
                            if budget:
                                async with budget[3]:
                                    if _check_workspace(budget[0], budget[1], budget[2]) + len(data) > budget[2]:
                                        raise ValueError('Parser workspace quota exceeded')
                                    await asyncio.to_thread(handle.write, data)
                                    handle.flush()
                            else:
                                await asyncio.to_thread(handle.write, data)
                        tail = decoder.decode(b'', final=True).encode('utf-8') if decoder else b''
                        size += len(tail)
                        if size > maximum:
                            raise ValueError('Parser artifact quota exceeded')
                        digest.update(tail)
                        if budget and tail:
                            async with budget[3]:
                                if _check_workspace(budget[0], budget[1], budget[2]) + len(tail) > budget[2]:
                                    raise ValueError('Parser workspace quota exceeded')
                                handle.write(tail)
                                handle.flush()
                        else:
                            handle.write(tail)
                        handle.flush()
                        os.fsync(handle.fileno())
                    part.replace(target)
                    return mime, digest.hexdigest(), size
            raise ValueError('Too many MinerU artifact redirects')
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            temporary = not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code in (408,429,500,502,503,504)
            if not temporary or attempt == 3:
                raise
            delay = _retry_delay(exc.response.headers.get('Retry-After') if isinstance(exc, httpx.HTTPStatusError) else None, attempt)
            if time.time()+delay >= deadline:
                raise TimeoutError('MinerU retry exceeds batch deadline') from exc
            logger.warning('MinerU download retry attempt=%s delay=%s status_code=%s',
                attempt + 1, delay, exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None)
            await asyncio.sleep(delay)
        finally:
            part.unlink(missing_ok=True)


async def _file_stream(path, chunk_size):
    with path.open('rb') as handle:
        while data := await asyncio.to_thread(handle.read, chunk_size):
            yield data


def _merge_artifact(root, batches, maximum, batch_maximum, budget=None):
    """Match legacy heading semantics, retaining only one bounded batch in memory."""
    from markdown_it import MarkdownIt
    parser, last_heading = MarkdownIt('commonmark'), None
    output = root / 'merged.md'
    part = root / 'merged.md.part'
    size, digest = 0, hashlib.sha256()
    try:
        with part.open('wb') as handle:
            for position, batch in enumerate(batches):
                path = root / f"batch-{batch['ordinal']:04d}.md"
                if path.stat().st_size > batch_maximum or compute_file_hash(path) != batch['markdown_hash']:
                    raise ValueError('Persisted Markdown changed or exceeds limit')
                with path.open('r', encoding='utf-8', newline='') as source:
                    text = source.read(batch_maximum + 1)
                lines = text.splitlines(keepends=True)
                headings = [token for token in parser.parse(text) if token.type == 'heading_open' and token.map]
                if headings:
                    first = headings[0]
                    start, end = first.map
                    first_source = ''.join(lines[start:end]).rstrip('\r\n')
                    if not ''.join(lines[:start]).strip() and last_heading == (first.tag, first_source):
                        text = ''.join(lines[end:])
                    last = headings[-1]
                    last_heading = (last.tag, ''.join(lines[last.map[0]:last.map[1]]).rstrip('\r\n'))
                data = (('\n\n' if position else '') + text).encode('utf-8')
                size += len(data)
                if size > maximum:
                    raise ValueError('Parser Markdown quota exceeded')
                if budget and _check_workspace(budget[0], budget[1], budget[2]) + len(data) > budget[2]:
                    raise ValueError('Parser workspace quota exceeded')
                digest.update(data)
                handle.write(data)
                if budget:
                    handle.flush()
            handle.flush()
            os.fsync(handle.fileno())
        part.replace(output)
        return output, digest.hexdigest(), size
    finally:
        part.unlink(missing_ok=True)




class PostgresBatchStore:
    """Each transition commits before the corresponding external side effect."""
    def __init__(self, upload_id, revision):
        self.upload_id, self.revision = upload_id, revision

    async def load(self, batch):
        from sqlalchemy import select
        from app.db import session_scope
        from app.models.parsing import ParseBatch
        async with session_scope() as session:
            row = await session.scalar(select(ParseBatch).where(ParseBatch.upload_id == self.upload_id,
                ParseBatch.revision == self.revision, ParseBatch.ordinal == batch['ordinal']))
            return ({**row.payload, '_db_version': row.version} if row else batch)

    async def save(self, batch, token=None):
        from sqlalchemy import func, select
        from app.db import session_scope
        from app.models.parsing import ParseBatch, ParseLease
        async with session_scope() as session:
            row = await session.scalar(select(ParseBatch).where(ParseBatch.upload_id == self.upload_id,
                ParseBatch.revision == self.revision, ParseBatch.ordinal == batch['ordinal']).with_for_update())
            payload = {key:value for key,value in batch.items() if not key.startswith('_')}
            if row is None:
                row = ParseBatch(id=str(uuid4()), upload_id=self.upload_id, revision=self.revision,
                    ordinal=batch['ordinal'], state=batch['state'], payload=payload, version=0)
                session.add(row)
            elif row.version != batch.get('_db_version', row.version):
                raise ValueError('Stale parsing batch writer')
            if token is not None:
                lease = await session.scalar(select(ParseLease).where(ParseLease.token == token,
                    ParseLease.kind == 'remote', ParseLease.expires_at > func.now(),
                    ParseLease.owner == f"{self.upload_id}:{self.revision}:{batch['ordinal']}").with_for_update())
                if lease is None:
                    raise ValueError('Parsing batch execution lease lost')
            row.version += 1
            row.payload, row.state = payload, batch['state']
            row.task_id = batch.get('task_id')
            if token is not None:
                row.lease_token = token
            from datetime import datetime, timezone
            row.deadline = datetime.fromtimestamp(batch['deadline'], timezone.utc) if batch.get('deadline') else None
            row.bytes_written = batch.get('markdown_bytes', 0)
            committed_version = row.version
        batch['_db_version'] = committed_version


def _import_legacy_batches(state, root, limits):
    """Validate v1 text-mode checksums before normalizing durable UTF-8 files.

    Old Windows writers translated LF to CRLF on disk, but hashed the text
    before that translation. Decode with the same universal-newline rules.
    """
    if state.get('version', 1) >= 2:
        return
    total = 0
    for batch in state['batches']:
        output = root / f"batch-{batch['ordinal']:04d}.md"
        if batch.get('state') != 'done' or not output.exists():
            continue
        if output.stat().st_size > limits.batch_markdown_bytes * 2:
            raise ValueError('Legacy Markdown exceeds configured quota')
        with output.open('r', encoding='utf-8') as handle:
            text = handle.read(limits.batch_markdown_bytes + 1)
        encoded = text.encode('utf-8')
        if len(encoded) > limits.batch_markdown_bytes:
            raise ValueError('Legacy Markdown exceeds configured quota')
        if hashlib.sha256(encoded).hexdigest() != batch.get('markdown_hash'):
            raise ValueError('Persisted legacy Markdown has changed')
        part = output.with_suffix('.import.part')
        try:
            with part.open('wb') as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            part.replace(output)
        finally:
            part.unlink(missing_ok=True)
        batch['markdown_bytes'] = len(encoded)
        total += len(encoded)
    if total > limits.markdown_bytes:
        raise ValueError('Legacy Markdown exceeds configured quota')


async def parse_document(path: Path, *, upload_id=None, limits=None, resources=None, batch_store=None):
    """Bounded document/batch pipeline. Production requires durable admission state."""
    from app.services.parser_resources import ParserLimits, resources as production_resources
    from app.services.pdf_process import run_pdf
    from app.services.parse_artifact import ParseArtifact
    if resources is None:
        if not upload_id:
            raise ValueError('Production parsing requires an admitted upload_id')
        resources = production_resources
    limits = limits or (await resources.get_limits(upload_id) if upload_id else ParserLimits())
    if isinstance(limits, dict):
        limits = ParserLimits.model_validate(limits)
    owner = upload_id or str(path.resolve())
    async with resources.capacity('document', owner, limits):
        paper = await run_pdf('inspect', path, limits=limits, resources=resources)
        root = settings.upload_path / 'parsed' / paper.paper_id
        root.mkdir(parents=True, exist_ok=True)
        manifest = root / 'manifest.json'
        if manifest.exists() and manifest.stat().st_size > 4 * 1024 * 1024:
            raise ValueError('Parser manifest quota exceeded')
        if manifest.exists():
            with manifest.open('rb') as handle:
                manifest_content = handle.read(4 * 1024 * 1024 + 1)
            if len(manifest_content) > 4 * 1024 * 1024:
                raise ValueError('Parser manifest quota exceeded')
            state = json.loads(manifest_content)
        else:
            state = {
            'version':2, 'original_hash':paper.file_hash, 'original_bytes':path.stat().st_size,
            'strategy':limits.preprocess_strategy}
        if state.get('original_hash') != paper.file_hash:
            raise ValueError('Parsing manifest does not match the original PDF')
        state = await run_pdf('prepare', path, root=root, state=state, limits=limits, resources=resources)
        used_bytes = _check_workspace(root, path, limits.workspace_bytes)
        if upload_id and hasattr(resources, 'set_usage'):
            await resources.set_usage(upload_id, used_bytes)
        await asyncio.to_thread(_import_legacy_batches, state, root, limits)
        revision = state.setdefault('revision', hashlib.sha256((paper.file_hash + state['strategy']).encode()).hexdigest()[:24])
        state['version'] = 2
        if batch_store is None:
            if not upload_id:
                raise ValueError('Explicit batch_store required for unregistered test parsing')
            batch_store = PostgresBatchStore(upload_id, revision)
        for index, batch in enumerate(state['batches']):
            state['batches'][index] = await batch_store.load(batch)
        # Materialize the complete batch inventory before any remote submission.
        for batch in state['batches']:
            await batch_store.save(batch)
        # Recover all existing remote facts before prepared siblings may submit.
        # Explicit offline providers may omit durable remote adoption.
        if upload_id and hasattr(resources, 'adopt_remote_batch'):
            for batch in state['batches']:
                if batch.get('state') not in {'done', 'failed'} and (
                        batch.get('task_id') or batch.get('state') == 'submission_unknown'):
                    await resources.adopt_remote_batch(f"{owner}:{revision}:{batch['ordinal']}")
        _save(manifest, state)
        queue = asyncio.Queue(maxsize=limits.batch_window)
        stopped, errors = asyncio.Event(), []
        if any(batch.get('state') == 'submission_unknown' and not batch.get('task_id')
               for batch in state['batches']):
            stopped.set()
        assets_lock = asyncio.Lock()
        budget = (root, path, limits.workspace_bytes, asyncio.Lock())
        api = getattr(settings,'mineru_base_url','https://mineru.net').rstrip('/')

        async def persist(batch, token=None):
            await batch_store.save(batch, token)
            _save(manifest,state)

        async def rate(kind, batch):
            while True:
                try:
                    await resources.rate_limit(kind, limits)
                    return
                except Exception as exc:
                    if getattr(exc,'status_code',None) != 429:
                        raise
                    delay = max(1, getattr(exc,'retry_after',1))
                    batch['next_at'] = time.time()+delay
                    await persist(batch)
                    if batch['next_at'] >= batch['deadline']:
                        raise TimeoutError('MinerU rate wait exceeds deadline') from exc
                    await asyncio.sleep(delay)

        async def process(batch, client):
            output = root / f"batch-{batch['ordinal']:04d}.md"
            if batch.get('state') == 'done' and output.exists() and _assets_intact(state,root):
                if compute_file_hash(output) != batch.get('markdown_hash'):
                    raise ValueError('Persisted Markdown has changed')
                return
            if batch.get('state') == 'submission_unknown' and not batch.get('task_id'):
                stopped.set()
                raise ValueError('MinerU submission outcome unknown; manual reconciliation required')
            if stopped.is_set() and not batch.get('task_id'):
                return
            batch.setdefault('deadline',time.time()+limits.batch_timeout)
            if batch['deadline'] <= time.time() and batch.get('task_id'):
                batch['deadline'] = time.time()+limits.batch_timeout
            deadline = batch['deadline']
            if batch.get('next_at', 0) > time.time():
                if batch['next_at'] >= deadline:
                    raise TimeoutError('MinerU deferred work exceeds deadline')
                await asyncio.sleep(batch['next_at'] - time.time())
            batch_owner = f"{owner}:{revision}:{batch['ordinal']}"
            async with _remote_slot(resources,batch_owner,limits,deadline,batch,persist) as lease:
                try:
                    if not batch.get('task_id'):
                        if stopped.is_set():
                            return
                        await rate('submit',batch)
                        batch.update(state='submission_unknown',parameters={'file_name':batch['filename'],
                            'language':limits.language,'enable_table':True,
                            'enable_formula':True,'is_ocr':batch['is_ocr']})
                        await persist(batch,lease.token)
                        try:
                            data=_api_data(await _request(client,'POST',api+'/api/v1/agent/parse/file',deadline=deadline,json=batch['parameters']))
                        except httpx.HTTPStatusError as exc:
                            if exc.response.status_code in (400,401,403,404,413,422,429):
                                batch['state']='prepared'
                                if exc.response.status_code == 429:
                                    batch['next_at']=time.time()+_retry_delay(exc.response.headers.get('Retry-After'),0)
                                await persist(batch,lease.token)
                            raise
                        batch.update(task_id=data['task_id'],file_url=data['file_url'],state='waiting-file')
                        await persist(batch,lease.token)
                    async def before_poll():
                        await rate('poll', batch)

                    async def defer_poll(delay):
                        batch['next_at'] = time.time() + delay
                        await persist(batch, lease.token)

                    while True:
                        data=_api_data(await _request(client,'GET',api+'/api/v1/agent/parse/'+batch['task_id'],
                            deadline=deadline,retry=True,before_attempt=before_poll,on_retry=defer_poll))
                        batch['remote_state']=data.get('state')
                        await persist(batch,lease.token)
                        if data.get('state')=='waiting-file':
                            file=root/batch['filename']
                            await _request(client,'PUT',batch['file_url'],deadline=deadline,
                                content=_file_stream(file,limits.io_chunk_bytes),headers={'Content-Length':str(file.stat().st_size)})
                            batch['state']='uploaded'
                            await persist(batch,lease.token)
                            _check_workspace(root, path, limits.workspace_bytes)
                        if data.get('state')=='failed':
                            batch['state']='failed'
                            await persist(batch,lease.token)
                            raise ValueError(f"MinerU parsing failed: {data.get('err_msg','unknown error')}")
                        if data.get('state')=='done':
                            url=data.get('markdown_url')
                            if not url:
                                raise ValueError('MinerU completed without Markdown artifact')
                            raw=root/f"batch-{batch['ordinal']:04d}.raw.md"
                            await _download(client,url,raw,deadline,limits.batch_markdown_bytes,markdown=True,budget=budget)
                            with raw.open('r', encoding='utf-8', newline='') as source:
                                markdown=source.read(limits.batch_markdown_bytes+1)
                            if not markdown.strip():
                                raise ValueError('MinerU returned empty Markdown')
                            markdown=await _assets(markdown,url,root,paper.paper_id,client,deadline,state,manifest,limits=limits,lock=assets_lock,budget=budget)
                            encoded=markdown.encode('utf-8')
                            if len(encoded)>limits.batch_markdown_bytes:
                                raise ValueError('Parser Markdown quota exceeded')
                            part=output.with_suffix('.part')
                            try:
                                async with budget[3]:
                                    if _check_workspace(root, path, limits.workspace_bytes) + len(encoded) > limits.workspace_bytes:
                                        raise ValueError('Parser workspace quota exceeded')
                                    await asyncio.to_thread(part.write_bytes,encoded)
                                    part.replace(output)
                            finally:
                                part.unlink(missing_ok=True)
                            batch.update(state='done',markdown_url=url,markdown_hash=hashlib.sha256(encoded).hexdigest(),markdown_bytes=len(encoded))
                            await persist(batch,lease.token)
                            if upload_id and hasattr(resources, 'set_usage'):
                                await resources.set_usage(upload_id, _check_workspace(root, path, limits.workspace_bytes))
                            if sum(item.get('markdown_bytes',0) for item in state['batches'])>limits.markdown_bytes:
                                raise ValueError('Parser Markdown quota exceeded')
                            return
                        if data.get('state') not in {'waiting-file','uploading','pending','running'}:
                            raise ValueError('Unknown MinerU task state')
                        delay=limits.poll_interval
                        if time.time()+delay>=deadline:
                            raise TimeoutError('MinerU batch deadline exceeded')
                        await asyncio.sleep(delay)
                except BaseException as exc:
                    stopped.set()
                    if batch.get('state') == 'submission_unknown' and not batch.get('task_id'):
                        logger.error('MinerU submission unknown upload_id=%s ordinal=%s error_type=%s',
                            upload_id, batch['ordinal'], type(exc).__name__)
                    if batch.get('state')=='submission_unknown' or (batch.get('task_id') and batch.get('remote_state') not in {'done','failed'}):
                        retained=lease.retain()
                        if hasattr(retained,'__await__'):
                            await retained
                    batch['last_error']={'type':type(exc).__name__,'at':datetime.now(timezone.utc).isoformat()}
                    await asyncio.shield(persist(batch,lease.token))
                    raise

        async def consumer(client):
            while True:
                batch=await queue.get()
                try:
                    if batch is None:
                        return
                    try:
                        # HTTPX read timeouts are idle limits. Enforce the batch
                        # wall-clock limit even for a peer that trickles bytes.
                        async with asyncio.timeout(limits.batch_timeout):
                            await process(batch,client)
                    except Exception as exc:
                        errors.append(exc)
                        stopped.set()
                finally:
                    queue.task_done()

        async with httpx.AsyncClient(follow_redirects=False) as client:
            workers=[asyncio.create_task(consumer(client)) for _ in range(limits.batches_per_document)]
            try:
                for batch in state['batches']:
                    await queue.put(batch)
                for _ in workers:
                    await queue.put(None)
                await asyncio.gather(*workers)
            finally:
                for worker in workers:
                    if not worker.done():
                        worker.cancel()
                await asyncio.gather(*workers,return_exceptions=True)
        if errors:
            unresolved = any(batch.get('state') == 'submission_unknown' or (
                batch.get('task_id') and batch.get('remote_state') not in {'done', 'failed'}) for batch in state['batches'])
            if unresolved:
                errors[0].keep_evidence = True
                errors[0].parser_error_code = ('mineru_submission_unknown' if any(
                    batch.get('state') == 'submission_unknown' for batch in state['batches']) else 'mineru_remote_unresolved')
            raise errors[0]
        if any(batch.get('state')!='done' for batch in state['batches']):
            raise ValueError('Parsing batch manifest is incomplete')
        merged,digest,size=await asyncio.to_thread(_merge_artifact,root,state['batches'],limits.markdown_bytes,limits.batch_markdown_bytes,budget)
        artifact=ParseArtifact(paper=paper.model_dump(mode='json'),revision=revision,manifest_ref=str(manifest.resolve()),
            batch_refs=[str((root/f"batch-{batch['ordinal']:04d}.md").resolve()) for batch in state['batches']],
            merged_ref=str(merged.resolve()),merged_sha256=digest,markdown_bytes=size,max_markdown_bytes=limits.markdown_bytes,
            manifest_sha256=compute_file_hash(manifest),
            batch_sha256=[batch['markdown_hash'] for batch in state['batches']],
            assets=[{'ref':str((root/'assets'/item['filename']).resolve()),
                     'sha256':item['hash'], 'bytes':(root/'assets'/item['filename']).stat().st_size}
                    for item in state.get('assets',{}).values()],
            statistics={'batches_total':len(state['batches']),'batches_completed':len(state['batches']),
                'images_bytes':sum(item.get('bytes',0) for item in state.get('assets',{}).values())})
        _save(root/'artifact.json',artifact.model_dump(mode='json'))
        if upload_id and hasattr(resources, 'set_usage'):
            await resources.set_usage(upload_id, _check_workspace(root, path, limits.workspace_bytes))
        return artifact
