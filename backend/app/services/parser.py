"""PDF parsing service using PyMuPDF."""

import hashlib
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

import fitz

from app.models.paper import ParsedPaper

logger = logging.getLogger(__name__)

ARXIV_ID_PATTERN = re.compile(r"\b(\d{4}\.\d{4,5})(?:v\d+)?\b")
YEAR_PATTERN = re.compile(r"\b(?:19|20)\d{2}\b")
AUTHOR_SEP_PATTERN = re.compile(r"(?:[,;]|\band\b|\n)")


def compute_file_hash(file_path: Path) -> str:
    """Return SHA-256 hex digest of a file."""
    hasher = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def compute_dedup_key(
    arxiv_id: str | None,
    title: str,
    first_author: str | None,
    year: int | None,
) -> str:
    """Produce a deduplication key.  Prefers arxiv_id; otherwise md5(title|first_author|year)."""
    if arxiv_id:
        return arxiv_id
    raw = f"{title}|{first_author or ''}|{year or ''}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def extract_arxiv_id(text: str) -> str | None:
    """Look for an arXiv identifier like 1706.03762 or 1706.03762v1."""
    match = ARXIV_ID_PATTERN.search(text)
    return match.group(1) if match else None


def _text_blocks(doc: fitz.Document) -> list[dict]:
    """Preserve reading text and typography for front-page metadata extraction."""
    blocks: list[dict] = []
    for page_num, page in enumerate(doc, start=1):
        for block in page.get_text("dict")["blocks"]:
            if block.get("type") != 0:
                continue
            lines = block.get("lines", [])
            spans = [span for line in lines for span in line["spans"]]
            blocks.append({
                "page": page_num,
                "y0": block["bbox"][1],
                "y1": block["bbox"][3],
                "font_size": max((span["size"] for span in spans), default=0),
                "text": "\n".join("".join(span["text"] for span in line["spans"]) for line in lines).strip(),
            })
    return blocks


def clean_text(raw: str) -> str:
    """Remove common header/footer artifacts and content after references."""
    lines = raw.splitlines()
    cleaned: list[str] = []
    past_references = False
    for line in lines:
        stripped = line.strip()
        # Skip empty lines at boundaries
        if not stripped:
            cleaned.append("")
            continue
        # Detect reference section start
        if re.match(r"^references?\s*$", stripped, re.IGNORECASE):
            past_references = True
            continue
        if past_references:
            continue
        # Skip common arXiv watermark lines
        if re.match(r"^arXiv:\d{4}\.\d{4,5}", stripped):
            continue
        cleaned.append(line)
    return "\n".join(cleaned)


def _frontmatter_noise(text: str) -> bool:
    normalized = " ".join(text.split())
    return bool(re.search(
        r"^(?:arxiv:|https?://|doi:|abstract\b|a\s+bstract\b|keywords?\b|"
        r"\d*[ .]*introduction\b|preprint\b|submitted\b)|"
        r"@|\b(?:university|institute|school of|department of|copyright)\b",
        normalized, re.IGNORECASE,
    ))


def _usable_metadata(value: str) -> bool:
    value = " ".join(value.split())
    return bool(value and len(value) <= 500 and not re.fullmatch(
        r"(?:untitled|anonymous|latex|microsoft word(?:\s*-.*)?|document\d*|.*\.(?:pdf|tex|docx?))",
        value, re.IGNORECASE,
    ))


def extract_title(blocks: list[dict]) -> str:
    """Choose prominent first-page text, never the longest author/affiliation block."""
    if not blocks:
        return "Unknown"
    first_page = min(block.get("page", 1) for block in blocks)
    candidates = []
    for block in blocks:
        text = block["text"].strip()
        if block.get("page", 1) != first_page or not text:
            continue
        if re.match(r"^(?:abstract|a\s+bstract)\b", " ".join(text.split()), re.IGNORECASE):
            break
        if _frontmatter_noise(text):
            continue
        # Some simple PDFs put title, author and abstract into a single block.
        if re.search(r"\n\s*abstract\b", text, re.IGNORECASE):
            text = text.splitlines()[0].strip()
        if len(text) > 500:
            continue
        candidates.append((block, " ".join(text.split())))
    if not candidates:
        return "Unknown"
    best = max(range(len(candidates)), key=lambda index: (candidates[index][0].get("font_size", 0), -index))
    block, title = candidates[best]
    size = block.get("font_size", 0)
    if size:
        bottom = block.get("y1", block.get("y0", 0) + size)
        for next_block, text in candidates[best + 1:]:
            if abs(next_block.get("font_size", 0) - size) > size * .1:
                break
            if next_block.get("y0", 0) - bottom > size * 1.8:
                break
            title += " " + text
            bottom = next_block.get("y1", next_block.get("y0", 0) + size)
    return title


def _author_names(text: str) -> list[str]:
    authors = []
    for part in AUTHOR_SEP_PATTERN.split(text):
        name = re.sub(r"[\d*†‡]+", "", part).strip(" ,; ")
        if name and not _frontmatter_noise(name) and len(name) <= 100:
            authors.append(name)
    return authors


def extract_authors(blocks: list[dict], title: str) -> list[str]:
    """Heuristic: find the block right after title that contains author-like names."""
    title_found = False
    normalized_title = " ".join(title.split())
    for b in blocks:
        text = b["text"].strip()
        if not text:
            continue
        if " ".join(text.split()) in normalized_title:
            title_found = True
            continue
        if not title_found:
            if normalized_title in " ".join(text.split()):
                title_found = True
                for line in text.splitlines()[1:]:
                    if re.match(r"^(?:abstract|introduction)\b", line.strip(), re.IGNORECASE):
                        break
                    if 2 <= len(line.strip()) <= 100 and not _frontmatter_noise(line):
                        return _author_names(line)
            continue
        if re.match(r"^(?:abstract|a\s+bstract|\d*[ .]*introduction)\b", " ".join(text.split()), re.IGNORECASE):
            break
        if _frontmatter_noise(text):
            continue
        # Skip very long blocks (these are abstract/body)
        if len(text) > 300:
            continue
        # Author blocks are typically short and contain commas
        if "," in text or ";" in text or "\n" in text:
            authors = _author_names(text)
            if 1 <= len(authors) <= 20:
                return authors
        # Single author line
        if 2 <= len(text) <= 80:
            return _author_names(text)
    return []


def extract_abstract(full_text: str) -> str:
    """Extract abstract text between 'Abstract' heading and next section heading."""
    pattern = re.compile(
        r"(?:^|\n)abstract\s*\n+(.+?)(?=\n\s*(?:\d+\.?\s+)?(?:introduction|references?)\b)",
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(full_text)
    if match:
        raw = match.group(1).strip()
        # Normalize whitespace
        return re.sub(r"\s+", " ", raw)
    # Fallback: first substantial paragraph
    paragraphs = [p.strip() for p in full_text.split("\n\n") if len(p.strip()) > 100]
    return paragraphs[0] if paragraphs else ""


def extract_year(text: str) -> int | None:
    """Extract the first plausible publication year from text."""
    matches = YEAR_PATTERN.findall(text)
    for m in matches:
        year = int(m)
        if 1990 <= year <= datetime.now(timezone.utc).year + 1:
            return year
    return None


def chunk_text(text: str, max_chars: int = 8000, overlap: int = 500) -> list[str]:
    """Split text into overlapping chunks for LLM processing."""
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        chunks.append(text[start:end])
        if end >= len(text):
            break
        start = end - overlap
    return chunks


def chunk_text_with_pages(
    blocks: list[dict],
    max_chars: int = 8000,
    overlap: int = 500,
) -> tuple[list[str], list[dict]]:
    """Split ordered PDF blocks while preserving approximate page ranges."""
    chunks: list[str] = []
    metadata: list[dict] = []
    current = ""
    current_pages: list[int] = []

    def flush() -> None:
        nonlocal current, current_pages
        text = current.strip()
        if not text:
            current = ""
            current_pages = []
            return
        pages = [page for page in current_pages if isinstance(page, int)]
        chunks.append(text)
        metadata.append(
            {
                "chunk_index": len(chunks) - 1,
                "page_start": min(pages) if pages else None,
                "page_end": max(pages) if pages else None,
                "section": "",
            }
        )
        current = text[-overlap:] if overlap > 0 else ""
        current_pages = [pages[-1]] if pages else []

    for block in blocks:
        text = str(block.get("text") or "").strip()
        if not text:
            continue
        page = block.get("page")
        if len(text) > max_chars:
            for part in chunk_text(text, max_chars=max_chars, overlap=overlap):
                if current and len(current) + 1 + len(part) > max_chars:
                    flush()
                current = f"{current}\n{part}".strip() if current else part
                if isinstance(page, int):
                    current_pages.append(page)
            continue
        candidate = f"{current}\n{text}".strip() if current else text
        if current and len(candidate) > max_chars:
            flush()
            candidate = f"{current}\n{text}".strip() if current else text
        current = candidate
        if isinstance(page, int):
            current_pages.append(page)

    flush()
    return chunks, metadata


def parse_pdf(
    file_path: Path,
    *,
    max_chars: int = 8000,
    overlap: int = 500,
) -> ParsedPaper:
    """Full pipeline: parse a PDF file and return a ParsedPaper."""
    filename = file_path.name
    logger.info("Parsing PDF: %s", filename)

    try:
        doc = fitz.open(str(file_path))
    except fitz.FileDataError as exc:
        logger.error("Invalid or corrupted PDF: %s", filename)
        raise ValueError(f"Cannot open PDF file: {exc}") from exc
    except Exception as exc:
        logger.error("Unexpected error opening PDF %s: %s", filename, exc)
        raise ValueError(f"Failed to parse PDF: {exc}") from exc

    try:
        blocks = _text_blocks(doc)
        metadata = doc.metadata or {}
        doc.close()

        # Sort blocks by page then y-position
        blocks.sort(key=lambda b: (b["page"], b["y0"]))

        layout_title = extract_title(blocks)
        metadata_title = " ".join((metadata.get("title") or "").split())
        title = metadata_title if _usable_metadata(metadata_title) and not _frontmatter_noise(metadata_title) else layout_title
        metadata_author = metadata.get("author") or ""
        authors = _author_names(metadata_author) if _usable_metadata(metadata_author) else []
        if not authors:
            authors = extract_authors(blocks, layout_title)
        raw_text = "\n".join(b["text"] for b in blocks)
        first_page_text = "\n".join(b["text"] for b in blocks if b["page"] == 1)
        full_text = clean_text(raw_text)

        arxiv_id = extract_arxiv_id(first_page_text)
        abstract = extract_abstract(full_text)
        year = extract_year(first_page_text) or extract_year(full_text)
        chunks, chunk_metadata = chunk_text_with_pages(
            blocks,
            max_chars=max_chars,
            overlap=overlap,
        )

        first_author = authors[0] if authors else None
        dedup_key = compute_dedup_key(arxiv_id, title, first_author, year)
        paper_id = arxiv_id or dedup_key
        file_hash = compute_file_hash(file_path)

        return ParsedPaper(
            paper_id=paper_id,
            title=title,
            authors=authors,
            year=year,
            abstract=abstract,
            arxiv_id=arxiv_id,
            filename=filename,
            full_text=full_text,
            chunks=chunks,
            chunk_metadata=chunk_metadata,
            dedup_key=dedup_key,
            file_hash=file_hash,
        )
    except ValueError:
        raise
    except Exception as exc:
        logger.error("Error during PDF parsing: %s", exc)
        raise ValueError(f"Failed to parse PDF: {exc}") from exc
