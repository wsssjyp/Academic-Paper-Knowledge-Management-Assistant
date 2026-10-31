from pathlib import Path

import fitz

from app.services.parser import (
    chunk_text,
    chunk_text_with_pages,
    clean_text,
    compute_dedup_key,
    extract_arxiv_id,
    extract_abstract,
    extract_authors,
    extract_title,
    extract_year,
    parse_pdf,
)


def test_chunk_text_has_overlap_and_full_coverage() -> None:
    text = "a" * 9000

    chunks = chunk_text(text, max_chars=1000, overlap=100)

    assert len(chunks) == 10
    assert chunks[0][-100:] == chunks[1][:100]
    assert chunks[0] == text[:1000]
    assert chunks[-1].endswith(text[-800:])


def test_chunk_text_with_pages_preserves_page_metadata() -> None:
    blocks = [
        {"page": 1, "y0": 0.0, "text": "a" * 700},
        {"page": 2, "y0": 0.0, "text": "b" * 700},
        {"page": 2, "y0": 20.0, "text": "c" * 700},
    ]

    chunks, metadata = chunk_text_with_pages(
        blocks,
        max_chars=1000,
        overlap=100,
    )

    assert len(chunks) == len(metadata)
    assert metadata[0]["page_start"] == 1
    assert metadata[-1]["page_end"] == 2
    assert any(item["page_start"] == 2 for item in metadata)


def test_clean_text_stops_at_references() -> None:
    text = (
        "Introduction paragraph\n\n"
        "Method paragraph\n\n"
        "References\n"
        "1. Some paper\n"
        "arXiv:2501.00001 watermark\n"
    )

    cleaned = clean_text(text)

    assert "Method paragraph" in cleaned
    assert "Some paper" not in cleaned
    assert "watermark" not in cleaned


def test_extract_arxiv_id_supports_versioned_ids() -> None:
    assert extract_arxiv_id("text 1706.03762v2 more") == "1706.03762"
    assert extract_arxiv_id("no identifier here") is None


def test_dedup_key_prefers_arxiv_id() -> None:
    arxiv_key = compute_dedup_key("1706.03762", "Attention", "Vaswani", 2017)
    hash_key = compute_dedup_key(None, "Attention", "Vaswani", 2017)

    assert arxiv_key == "1706.03762"
    assert len(hash_key) == 32
    assert hash_key.isalnum()


def test_abstract_and_year_extraction() -> None:
    text = "Abstract\nThis paper studies attention mechanisms in depth.\n1 Introduction"

    assert extract_abstract(text) == (
        "This paper studies attention mechanisms in depth."
    )
    assert extract_year("Published 2019 and revised in 2021") == 2019


def test_extract_title_and_authors_from_block_order() -> None:
    title = "This is a very long test paper title about neural attention mechanisms"
    blocks = [
        {"page": 1, "y0": 0.0, "text": title},
        {
            "page": 1,
            "y0": 20.0,
            "text": "Ashish Vaswani, Noam Shazeer",
        },
        {
            "page": 1,
            "y0": 40.0,
            "text": "Abstract",
        },
    ]

    assert extract_title(blocks) == title
    assert extract_authors(blocks, title) == ["Ashish Vaswani", "Noam Shazeer"]


def test_parse_pdf_returns_structured_paper(tmp_path: Path) -> None:
    pdf_path = tmp_path / "paper.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text(
        (72, 72),
        "Test Paper Title\nTest Author\nAbstract\nAttention-based test abstract.\nIntroduction",
    )
    doc.save(pdf_path)
    doc.close()

    paper = parse_pdf(pdf_path)

    assert paper.filename == "paper.pdf"
    assert paper.title
    assert paper.chunks
    assert paper.file_hash
    assert paper.dedup_key


def test_metadata_prevents_long_author_line_becoming_title(tmp_path: Path) -> None:
    path = tmp_path / "metadata.pdf"
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 60), "A Short Title", fontsize=16)
        page.insert_text((72, 100), "Alice Researcher1, Bob Scientist2, Carol Author3", fontsize=10)
        page.insert_text((15, 150), "arXiv:2603.27993v1 [cs.CV] 30 Mar 2026", fontsize=20)
        page.insert_text((72, 200), "Abstract", fontsize=12)
        page.insert_text((72, 230), "A sufficiently long abstract about careful PDF metadata extraction.")
        doc.set_metadata({"title": "A Short Title", "author": "Alice Researcher; Bob Scientist; Carol Author"})
        doc.save(path)
    parsed = parse_pdf(path)
    assert parsed.title == "A Short Title"
    assert parsed.authors == ["Alice Researcher", "Bob Scientist", "Carol Author"]
    assert parsed.arxiv_id == "2603.27993"
    assert parsed.year == 2026
    assert "arXiv:" not in parsed.full_text


def test_layout_joins_title_blocks_and_ignores_larger_watermark():
    blocks = [
        {"page": 1, "y0": 40, "y1": 58, "font_size": 18, "text": "Progressive Prompt-Guided Reasoning"},
        {"page": 1, "y0": 62, "y1": 80, "font_size": 18, "text": "for Referring Image Segmentation"},
        {"page": 1, "y0": 100, "font_size": 10, "text": "Alice Researcher1, Bob Scientist2"},
        {"page": 1, "y0": 120, "font_size": 25, "text": "arXiv:2603.27993v1 [cs.CV] 30 Mar 2026"},
        {"page": 1, "y0": 170, "font_size": 12, "text": "Abstract"},
    ]
    title = extract_title(blocks)
    assert title == "Progressive Prompt-Guided Reasoning for Referring Image Segmentation"
    assert extract_authors(blocks, title) == ["Alice Researcher", "Bob Scientist"]


def test_default_document_metadata_does_not_override_layout(tmp_path: Path):
    path = tmp_path / "document.pdf"
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 70), "Real Research Title", fontsize=18)
        page.insert_text((72, 110), "Alice Researcher", fontsize=10)
        doc.set_metadata({"title": "Microsoft Word - document.docx", "author": "Anonymous"})
        doc.save(path)
    parsed = parse_pdf(path)
    assert parsed.title == "Real Research Title"
    assert parsed.authors == ["Alice Researcher"]
