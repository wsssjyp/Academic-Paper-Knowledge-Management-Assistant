from app.services.paper_search import (
    ExternalPaper,
    ExternalPaperSearchService,
    deduplicate_papers,
    parse_arxiv_atom,
    parse_openalex,
    parse_semantic_scholar,
)


def test_parse_arxiv_atom() -> None:
    xml = """\
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2401.00001v1</id>
    <title>Retrieval   Study</title>
    <summary>An abstract.</summary>
    <published>2024-01-01T00:00:00Z</published>
    <author><name>Alice</name></author>
    <link title="pdf" href="https://example.com/paper.pdf" />
  </entry>
</feed>
"""

    papers = parse_arxiv_atom(xml, limit=10)

    assert len(papers) == 1
    assert papers[0].source == "arxiv"
    assert papers[0].source_id == "2401.00001v1"
    assert papers[0].title == "Retrieval Study"
    assert papers[0].year == 2024


def test_parse_openalex_and_semantic_scholar() -> None:
    openalex = parse_openalex(
        {
            "results": [
                {
                    "id": "https://openalex.org/W1",
                    "title": "OpenAlex Paper",
                    "publication_year": 2023,
                    "doi": "https://doi.org/10.1/example",
                    "authorships": [
                        {"author": {"display_name": "Bob"}},
                    ],
                }
            ]
        },
        limit=10,
    )
    semantic = parse_semantic_scholar(
        {
            "data": [
                {
                    "paperId": "s2-1",
                    "title": "Semantic Paper",
                    "abstract": "Abstract",
                    "year": 2022,
                    "authors": [{"name": "Carol"}],
                    "externalIds": {"DOI": "10.2/example"},
                }
            ]
        },
        limit=10,
    )

    assert openalex[0].doi == "10.1/example"
    assert semantic[0].source_id == "s2-1"
    assert semantic[0].authors == ["Carol"]


def test_deduplicate_external_papers() -> None:
    papers = [
        ExternalPaper(source="arxiv", source_id="1", title="Same", doi="10.1/x"),
        ExternalPaper(
            source="openalex",
            source_id="2",
            title="Same",
            doi="10.1/x",
        ),
        ExternalPaper(source="openalex", source_id="3", title="Different"),
    ]

    result = deduplicate_papers(papers)

    assert len(result) == 2
    assert result[0].source == "arxiv"


def test_external_search_aggregates_sources_and_errors() -> None:
    import asyncio

    async def scenario() -> None:
        service = ExternalPaperSearchService()

        async def fake_search_one(client, source, query, limit):
            if source == "openalex":
                raise RuntimeError("openalex unavailable")
            return [
                ExternalPaper(
                    source=source,
                    source_id=f"{source}-1",
                    title=f"{source} paper",
                )
            ]

        service._search_one = fake_search_one  # type: ignore[method-assign]
        response = await service.search("retrieval", limit=10)

        assert response.sources_used == ["arxiv", "semantic_scholar"]
        assert response.errors == {"openalex": "Tool execution failed"}
        assert response.error_details["openalex"]["code"] == "internal_error"
        assert len(response.papers) == 2

    asyncio.run(scenario())
