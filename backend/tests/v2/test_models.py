from app.v2.models import Base


def test_v2_metadata_contains_required_tables_and_schemas() -> None:
    table_names = set(Base.metadata.tables)
    assert {
        "app.users",
        "app.auth_sessions",
        "app.threads",
        "app.messages",
        "app.runs",
        "app.artifacts",
        "app.events",
        "app.papers",
        "app.chunks",
        "app.directions",
        "app.methods",
        "app.paper_relations",
        "app.uploads",
        "app.bm25_state",
    }.issubset(table_names)

