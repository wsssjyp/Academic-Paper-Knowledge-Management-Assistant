"""Offline regression for source-preserving chapter chunks and context caching."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models.paper import ParsedPaper
from app.services import semantic_chunking as sc


def paper(markdown: str) -> ParsedPaper:
    return ParsedPaper(paper_id="a" * 64, file_hash="a" * 64, filename="paper.pdf", title="Example", full_text=markdown)


def sizes(monkeypatch, *, target=3000, maximum=6000, index=8000, upload_path=Path("unused")):
    monkeypatch.setattr(sc, "settings", SimpleNamespace(semantic_chunk_target_chars=target, semantic_chunk_max_chars=maximum, index_max_chars=index, upload_path=upload_path, chat_model="test"))


def test_custom_headings_and_reference_subtree(monkeypatch):
    sizes(monkeypatch)
    source = "Opening paragraph.\n\n# An Unusual Idea\n\nFirst paragraph.\n\n## Details\n\nSecond paragraph.\n\n# References\n\n[1] Excluded\n\n## More sources\n\nExcluded too\n\n# Appendix A\n\nAppendix survives."
    chunks, metadata = sc.build_chunks(paper(source))
    assert chunks == ["Opening paragraph.", "First paragraph.", "Second paragraph.", "Appendix survives."]
    assert metadata[0]["chapter_path"] == ["未命名章节"]
    assert metadata[2]["chapter_path"] == ["An Unusual Idea", "Details"]
    assert all(item["page_start"] is None and item["page_end"] is None for item in metadata)
    assert metadata[1]["previous_chunk_id"] == metadata[0]["chunk_id"]
    assert metadata[0]["next_chunk_id"] == metadata[1]["chunk_id"]


def test_whole_paragraphs_without_overlap(monkeypatch):
    sizes(monkeypatch, target=30, maximum=60)
    source = "a" * 20 + "\n\n" + "b" * 20 + "\n\n" + "c" * 20
    chunks, _ = sc.build_chunks(paper(source))
    assert chunks == ["a" * 20, "b" * 20, "c" * 20]


def test_long_paragraph_preserves_every_character(monkeypatch):
    sizes(monkeypatch, target=30, maximum=45)
    original = "第一句话。" * 20 + "a" * 100
    chunks, metadata = sc.build_chunks(paper(original))
    assert "".join(chunks) == original
    assert all(len(chunk) <= 45 for chunk in chunks)
    assert all(item["fragment_count"] > 1 for item in metadata)


def test_list_and_code_stay_whole(monkeypatch):
    sizes(monkeypatch, target=20, maximum=100)
    source = "# M\n\n- first item\n- second item\n\n```python\nx = 1\ny = 2\n```"
    chunks, _ = sc.build_chunks(paper(source))
    assert chunks == ["- first item\n- second item", "```python\nx = 1\ny = 2\n```"]


@pytest.mark.parametrize("opening,closing", [("$$", "$$"), (r"\[", r"\]")])
def test_display_formula_with_blank_lines_is_one_ast_block(monkeypatch, opening, closing):
    sizes(monkeypatch, target=20, maximum=200)
    formula = opening + "\na = b + c\n\n\\sum_{i=1}^{n} x_i = y\n" + closing
    source = "# Method\n\nBefore.\n\n" + formula + "\n\nAfter."
    chunks, metadata = sc.build_chunks(paper(source))
    formula_index = chunks.index(formula)
    assert metadata[formula_index]["source_block_type"] == "math_block"
    assert metadata[formula_index]["fragment_count"] == 1
    assert chunks == ["Before.", formula, "After."]


def test_oversized_display_formula_has_fragment_relationship(monkeypatch):
    sizes(monkeypatch, target=20, maximum=40)
    formula = "$$\n" + "x" * 100 + "\n\n+ y\n$$"
    chunks, metadata = sc.build_chunks(paper(formula))
    assert "".join(chunks) == formula
    assert all(len(chunk) <= 40 for chunk in chunks)
    assert all(item["source_block_type"] == "math_block" for item in metadata)
    assert [item["fragment_index"] for item in metadata] == list(range(len(chunks)))
    assert all(item["fragment_count"] == len(chunks) for item in metadata)
    assert len({(item["source_line_start"], item["source_line_end"]) for item in metadata}) == 1


def test_html_table_rows_repeat_header_and_notes(monkeypatch):
    sizes(monkeypatch, target=25, maximum=60)
    rows = "".join(f"<tr><td>row{i}</td><td>1234567890</td></tr>" for i in range(5))
    source = "<table><caption>Table 1: Scores</caption><tr><th>Name</th><th>Score</th></tr>" + rows + "</table>\n\nNote: fixed."
    chunks, metadata = sc.build_chunks(paper(source))
    tables = [(chunk, item) for chunk, item in zip(chunks, metadata) if item["content_type"] == "table"]
    assert len(tables) > 1
    assert len({item["table_id"] for _, item in tables}) == 1
    assert all("Name | Score" in chunk and "Note: fixed." in chunk for chunk, _ in tables)
    assert all(len(chunk) <= 60 for chunk, _ in tables)
    assert sum(chunk.count("row") for chunk, _ in tables) == 5


def test_images_require_description_and_numbered_refs(monkeypatch):
    sizes(monkeypatch)
    source = "# Result\n\n![Figure 2: Loss curve](/api/papers/id/assets/image.png)\n\nFigure 2 shows converged loss.\n\n![](/api/papers/id/assets/empty.png)"
    chunks, metadata = sc.build_chunks(paper(source))
    images = [(chunk, item) for chunk, item in zip(chunks, metadata) if item["content_type"] == "image"]
    assert len(images) == 1
    assert "Loss curve" in images[0][0]
    assert "converged loss" in images[0][0]
    assert images[0][1]["asset_url"].endswith("image.png")
    text_item = next(item for item in metadata if item["content_type"] == "text")
    assert images[0][1]["image_id"] in text_item["related_asset_ids"]


def test_revision_and_ids_are_stable_and_content_sensitive(monkeypatch):
    sizes(monkeypatch)
    first = sc.build_chunks(paper("# X\n\nfirst"))
    assert first == sc.build_chunks(paper("# X\n\nfirst"))
    assert first[1][0]["chunk_id"] != sc.build_chunks(paper("# X\n\nchanged"))[1][0]["chunk_id"]


def test_duplicate_numbers_do_not_associate_and_mixed_prose_survives(monkeypatch):
    sizes(monkeypatch)
    source = "Prose before ![Figure 1: A](a.png) prose after.\n\n![Figure 1: B](b.png)\n\nFigure 1 is ambiguous."
    chunks, metadata = sc.build_chunks(paper(source))
    images = [item for item in metadata if item["content_type"] == "image"]
    assert len(images) == 2
    assert all(item["association_status"] == "unassociated" for item in images)
    assert any("Prose before  prose after." == chunk for chunk in chunks) or any("Prose before  prose after." in chunk for chunk in chunks)
    assert all(not item.get("related_asset_ids") for item in metadata if item["content_type"] == "text")


def test_multiple_images_use_individual_numbers_and_table_images_caption_only(monkeypatch):
    sizes(monkeypatch)
    source = "![Figure 1: Curve](a.png) ![Figure 2: Scores](b.png)\n\nFigure 1 supports A.\n\nFigure 2 supports B.\n\n![Table 3: Results](c.png)"
    chunks, metadata = sc.build_chunks(paper(source))
    figures = [(chunk, item) for chunk, item in zip(chunks, metadata) if item["content_type"] == "image"]
    assert len(figures) == 2
    assert figures[0][1]["original_numbers"] == ["1"]
    assert figures[1][1]["original_numbers"] == ["2"]
    assert "supports B" not in figures[0][0]
    assert "supports A" not in figures[1][0]
    table = next(item for item in metadata if item["content_type"] == "table")
    assert table["processing_status"] == "caption_only"
    assert table["table_id"] and table["image_id"]


def test_missing_frontmatter_uses_explicit_markdown():
    value = paper("# Real Paper Title\n\n## Abstract\n\nExplicit abstract.\n\n## Method\n\nBody")
    value.title = value.paper_id
    sc._enrich_frontmatter(value)
    assert value.title == "Real Paper Title"
    assert value.abstract == "Explicit abstract."


def test_evidence_has_full_source_and_required_metadata(monkeypatch):
    sizes(monkeypatch)
    chunks, metadata = sc.build_chunks(paper("Original **text**."))
    item = {**metadata[0], "context_prefix": "介绍研究方法。"}
    serialized = sc.serialize_evidence(chunks[0], item)
    assert serialized.endswith("Original **text**.")
    assert "Table ID: none\nImage ID: none" in serialized
    with pytest.raises(ValueError, match="missing"):
        sc.serialize_evidence(chunks[0], metadata[0])
    sizes(monkeypatch, index=30)
    with pytest.raises(ValueError, match="exceeds"):
        sc.serialize_evidence(chunks[0], item)


@pytest.mark.asyncio
async def test_enrichment_cache_does_not_replace_source(monkeypatch, tmp_path):
    sizes(monkeypatch, upload_path=tmp_path)
    generator = AsyncMock(return_value="介绍原始实验结果。")
    monkeypatch.setattr(sc, "_generate_prefix", generator)
    first = await sc.enrich_paper(paper("# Experiments\n\nOriginal results."))
    second = await sc.enrich_paper(paper("# Experiments\n\nOriginal results."))
    assert first.chunks == ["Original results."]
    assert first.chunk_metadata == second.chunk_metadata
    assert generator.await_count == 1
    assert list(tmp_path.rglob("*.json"))


@pytest.mark.asyncio
async def test_invalid_prefix_does_not_create_index(monkeypatch, tmp_path):
    sizes(monkeypatch, upload_path=tmp_path)
    monkeypatch.setattr(sc, "_generate_prefix", AsyncMock(return_value="x" * 121))
    with pytest.raises(ValueError, match="invalid"):
        await sc.enrich_paper(paper("Original"))
    assert not list(tmp_path.rglob("*.json"))


@pytest.mark.asyncio
async def test_empty_output_is_not_window_chunked(monkeypatch, tmp_path):
    sizes(monkeypatch, upload_path=tmp_path)
    with pytest.raises(ValueError, match="no indexable"):
        await sc.enrich_paper(paper("# References\n\nOnly references"))


@pytest.mark.asyncio
@pytest.mark.parametrize("second,success", [('{"context_prefix":"主题简述。"}', True), ('{"context_prefix":""}', False)])
async def test_model_output_gets_at_most_one_correction(monkeypatch, second, success):
    sizes(monkeypatch)
    sc.settings.resolved_chat_api_key = "test"
    sc.settings.chat_base_url = "https://example.invalid"
    def response(content):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])
    create = AsyncMock(side_effect=[response("invalid json"), response(second)])
    close = AsyncMock()
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=close)
    monkeypatch.setattr(sc, "AsyncOpenAI", lambda **kwargs: client)
    value = paper("Source")
    _, metadata = sc.build_chunks(value)
    if success:
        assert await sc._generate_prefix(value, "Source", metadata[0]) == "主题简述。"
    else:
        with pytest.raises(ValueError, match="one correction"):
            await sc._generate_prefix(value, "Source", metadata[0])
    assert create.await_count == 2
    close.assert_awaited_once()
