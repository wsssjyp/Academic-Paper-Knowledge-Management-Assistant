"""Neo4j graph database operations for knowledge graph v2."""

from __future__ import annotations

import json
import logging

from neo4j import AsyncGraphDatabase, AsyncManagedTransaction

from app.config import settings
from app.models.paper import ParsedPaper, TagSet, format_result_summary
from app.models.schema import NodeLabel, RelationType
from app.services.entity_canonicalization import (
    canonicalize_method,
    deduplicate_names,
    deduplicate_strings,
)

logger = logging.getLogger(__name__)

MAX_DIRECTIONS = 5
MAX_PROPOSED_METHODS = 3
MAX_COMPARED_METHODS = 1
MAX_METHOD_NODES = 4
MAX_METHOD_IMPROVEMENTS = 2

_METHOD_EDGE_TYPES = {
    RelationType.PROPOSES.value,
    RelationType.COMPARES_WITH.value,
    RelationType.IMPROVES_ON.value,
}
_ALLOWED_RELATION_TYPES = {
    RelationType.BELONGS_TO.value,
    RelationType.PROPOSES.value,
    RelationType.COMPARES_WITH.value,
    RelationType.IMPROVES_ON.value,
}
_RELATION_RULES = {
    RelationType.BELONGS_TO.value: (
        NodeLabel.PAPER.value,
        "paper_id",
        NodeLabel.DIRECTION.value,
        "name",
    ),
    RelationType.PROPOSES.value: (
        NodeLabel.PAPER.value,
        "paper_id",
        NodeLabel.METHOD.value,
        "name",
    ),
    RelationType.COMPARES_WITH.value: (
        NodeLabel.PAPER.value,
        "paper_id",
        NodeLabel.METHOD.value,
        "name",
    ),
    RelationType.IMPROVES_ON.value: (
        NodeLabel.METHOD.value,
        "name",
        NodeLabel.METHOD.value,
        "name",
    ),
}


class GraphStore:
    """Manages Neo4j graph operations for paper knowledge graph v2."""

    def __init__(self) -> None:
        self._driver = AsyncGraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password),
        )

    async def close(self) -> None:
        """Close the driver connection."""
        await self._driver.close()

    # -- Schema initialization -------------------------------------------------

    async def init_schema(self) -> None:
        """Create uniqueness constraints for Paper, Direction, and Method."""
        constraints = [
            f"CREATE CONSTRAINT IF NOT EXISTS FOR (p:{NodeLabel.PAPER}) REQUIRE p.paper_id IS UNIQUE",
            f"CREATE CONSTRAINT IF NOT EXISTS FOR (d:{NodeLabel.DIRECTION}) REQUIRE d.name IS UNIQUE",
            f"CREATE CONSTRAINT IF NOT EXISTS FOR (m:{NodeLabel.METHOD}) REQUIRE m.name IS UNIQUE",
        ]
        async with self._driver.session() as session:
            for stmt in constraints:
                try:
                    await session.run(stmt)
                except Exception as exc:
                    logger.warning(
                        "Constraint statement failed (may already exist): %s",
                        exc,
                    )
        logger.info("Graph schema initialized")

    # -- Paper creation --------------------------------------------------------

    async def create_paper(self, paper: ParsedPaper, tags: TagSet) -> None:
        """Create or merge a Paper node and graph v2 relationships."""
        async with self._driver.session() as session:
            await session.execute_write(self._create_paper_tx, paper, tags)
        logger.info("Paper %s written to Neo4j", paper.paper_id)

    @staticmethod
    async def _create_paper_tx(
        tx: AsyncManagedTransaction,
        paper: ParsedPaper,
        tags: TagSet,
    ) -> None:
        normalized = GraphStore._normalize_tags(tags)

        await tx.run(
            f"""
            MERGE (p:{NodeLabel.PAPER} {{paper_id: $paper_id}})
            SET p.title = $title,
                p.authors = $authors,
                p.year = $year,
                p.abstract = $abstract,
                p.arxiv_id = $arxiv_id,
                p.filename = $filename,
                p.dedup_key = $dedup_key,
                p.file_hash = $file_hash,
                p.raw_keywords = $raw_keywords,
                p.directions = $directions,
                p.proposed_methods = $proposed_methods,
                p.compared_methods = $compared_methods,
                p.innovations = $innovations,
                p.datasets = $datasets,
                p.result_summaries = $result_summaries,
                p.method_improvements = $method_improvements
            """,
            paper_id=paper.paper_id,
            title=paper.title,
            authors=paper.authors,
            year=paper.year,
            abstract=paper.abstract,
            arxiv_id=paper.arxiv_id,
            filename=paper.filename,
            dedup_key=paper.dedup_key,
            file_hash=paper.file_hash,
            raw_keywords=normalized["raw_keywords"],
            directions=normalized["directions"],
            proposed_methods=normalized["proposed_methods"],
            compared_methods=normalized["compared_methods"],
            innovations=normalized["innovations"],
            datasets=normalized["datasets"],
            result_summaries=normalized["result_summaries"],
            method_improvements=json.dumps(
                normalized["method_improvements"],
                ensure_ascii=False,
            ),
        )

        for direction in normalized["directions"]:
            await tx.run(
                f"""
                MERGE (d:{NodeLabel.DIRECTION} {{name: $name}})
                WITH d
                MATCH (p:{NodeLabel.PAPER} {{paper_id: $paper_id}})
                MERGE (p)-[:{RelationType.BELONGS_TO}]->(d)
                """,
                name=direction,
                paper_id=paper.paper_id,
            )

        for method in normalized["proposed_methods"]:
            await tx.run(
                f"""
                MERGE (m:{NodeLabel.METHOD} {{name: $name}})
                WITH m
                MATCH (p:{NodeLabel.PAPER} {{paper_id: $paper_id}})
                MERGE (p)-[:{RelationType.PROPOSES}]->(m)
                """,
                name=method,
                paper_id=paper.paper_id,
            )

        for method in normalized["compared_methods"]:
            await tx.run(
                f"""
                MERGE (m:{NodeLabel.METHOD} {{name: $name}})
                WITH m
                MATCH (p:{NodeLabel.PAPER} {{paper_id: $paper_id}})
                MERGE (p)-[:{RelationType.COMPARES_WITH}]->(m)
                """,
                name=method,
                paper_id=paper.paper_id,
            )

        final_method_keys = {
            method.casefold()
            for method in (
                normalized["proposed_methods"]
                + normalized["compared_methods"]
            )
        }
        for improvement in normalized["method_improvements"]:
            improved = improvement["improved_method"]
            baseline = improvement["baseline_method"]
            if (
                improved.casefold() not in final_method_keys
                or baseline.casefold() not in final_method_keys
            ):
                continue
            await tx.run(
                f"""
                MATCH (improved:{NodeLabel.METHOD} {{name: $improved}})
                MATCH (baseline:{NodeLabel.METHOD} {{name: $baseline}})
                MERGE (improved)-[:{RelationType.IMPROVES_ON}]->(baseline)
                """,
                improved=improved,
                baseline=baseline,
            )

    @staticmethod
    def _normalize_tags(tags: TagSet) -> dict:
        directions = deduplicate_names(
            tags.directions,
            "direction",
            MAX_DIRECTIONS,
        )
        proposed_methods = deduplicate_names(
            tags.proposed_methods,
            "method",
            MAX_PROPOSED_METHODS,
        )
        compared_methods = deduplicate_names(
            tags.compared_methods,
            "method",
            MAX_COMPARED_METHODS,
        )
        proposed_keys = {method.casefold() for method in proposed_methods}
        compared_methods = [
            method
            for method in compared_methods
            if method.casefold() not in proposed_keys
        ]
        final_methods = deduplicate_names(
            proposed_methods + compared_methods,
            "method",
            MAX_METHOD_NODES,
        )
        final_method_keys = {method.casefold() for method in final_methods}
        proposed_methods = [
            method
            for method in proposed_methods
            if method.casefold() in final_method_keys
        ]
        compared_methods = [
            method
            for method in compared_methods
            if method.casefold() in final_method_keys
        ]

        result_summaries = deduplicate_strings(tags.result_summaries)
        if not result_summaries and tags.results:
            result_summaries = deduplicate_strings(
                [
                    format_result_summary(result)
                    for result in tags.results
                    if isinstance(result, dict) and format_result_summary(result)
                ]
            )

        return {
            "raw_keywords": deduplicate_strings(tags.raw_keywords),
            "directions": directions,
            "proposed_methods": proposed_methods,
            "compared_methods": compared_methods,
            "innovations": deduplicate_strings(tags.innovations),
            "datasets": deduplicate_strings(tags.datasets),
            "result_summaries": result_summaries,
            "method_improvements": GraphStore._normalize_improvements(
                tags.method_improvements
            ),
        }

    @staticmethod
    def _normalize_improvements(value: object) -> list[dict]:
        if not isinstance(value, list):
            return []
        output: list[dict] = []
        seen: set[tuple[str, str, str]] = set()
        for item in value:
            if not isinstance(item, dict):
                continue
            raw_improved = item.get("improved_method")
            raw_baseline = item.get("baseline_method")
            if not isinstance(raw_improved, str) or not isinstance(
                raw_baseline, str
            ):
                continue
            improved = canonicalize_method(raw_improved)
            baseline = canonicalize_method(raw_baseline)
            description = (
                item.get("description", "").strip()
                if isinstance(item.get("description"), str)
                else ""
            )
            if not improved or not baseline:
                continue
            key = (
                improved.casefold(),
                baseline.casefold(),
                description.casefold(),
            )
            if key in seen:
                continue
            seen.add(key)
            output.append(
                {
                    "improved_method": improved,
                    "baseline_method": baseline,
                    "description": description,
                }
            )
            if len(output) >= MAX_METHOD_IMPROVEMENTS:
                break
        return output

    # -- Subgraph retrieval ----------------------------------------------------

    async def get_paper_subgraph(self, paper_id: str) -> dict:
        """Return the 1-hop subgraph around a paper as a JSON-serializable dict."""
        async with self._driver.session() as session:
            result = await session.run(
                f"""
                MATCH (p:{NodeLabel.PAPER} {{paper_id: $paper_id}})
                OPTIONAL MATCH (p)-[r]->(n)
                WHERE type(r) IN [
                    '{RelationType.BELONGS_TO}',
                    '{RelationType.PROPOSES}',
                    '{RelationType.COMPARES_WITH}',
                    '{RelationType.IMPROVES_ON}'
                ]
                CALL {{
                    WITH n, p
                    OPTIONAL MATCH (other:{NodeLabel.PAPER})
                        -[:{RelationType.PROPOSES}|{RelationType.COMPARES_WITH}]->
                        (target:{NodeLabel.METHOD})
                    WHERE target = n AND other <> p
                    RETURN count(DISTINCT other) AS paper_count
                }}
                RETURN p, collect(
                    CASE WHEN n IS NULL THEN null
                    ELSE {{
                        type: type(r),
                        target: n,
                        paper_count: paper_count
                    }}
                    END
                ) AS edges
                """,
                paper_id=paper_id,
            )
            record = await result.single()
        if record is None:
            return {"paper": None, "edges": []}

        paper_node = record["p"]
        edges: list[dict] = []
        for edge in record["edges"]:
            if not edge:
                continue
            edge_type = edge.get("type")
            target = self._serialize_edge_target(edge)
            if edge_type not in _ALLOWED_RELATION_TYPES or target is None:
                continue
            edges.append(
                {
                    "type": edge_type,
                    "target": target,
                }
            )
        return {
            "paper": self._paper_properties(paper_node),
            "edges": edges,
        }

    async def get_research_context(self, paper_id: str) -> dict:
        """Return direct and second-hop context useful for recommendations."""
        async with self._driver.session() as session:
            result = await session.run(
                f"""
                MATCH (p:{NodeLabel.PAPER} {{paper_id: $paper_id}})
                OPTIONAL MATCH (p)-[r1]->(n1)
                WHERE type(r1) IN [
                    '{RelationType.BELONGS_TO}',
                    '{RelationType.PROPOSES}',
                    '{RelationType.COMPARES_WITH}',
                    '{RelationType.IMPROVES_ON}'
                ]
                OPTIONAL MATCH (n1)-[r2]->(n2)
                WHERE type(r2) IN [
                    '{RelationType.BELONGS_TO}',
                    '{RelationType.PROPOSES}',
                    '{RelationType.COMPARES_WITH}',
                    '{RelationType.IMPROVES_ON}'
                ]
                RETURN p,
                    collect(DISTINCT r1) AS first_edges,
                    collect(DISTINCT n1) AS first_nodes,
                    collect(DISTINCT r2) AS second_edges,
                    collect(DISTINCT n2) AS second_nodes
                """,
                paper_id=paper_id,
            )
            record = await result.single()
        if record is None:
            return {"paper": None, "edges": [], "nodes": []}

        first_edges = [
            edge
            for rel in record["first_edges"]
            if rel is not None
            if (edge := self._relationship_to_edge(rel)) is not None
        ]
        second_edges = [
            edge
            for rel in record["second_edges"]
            if rel is not None
            if (edge := self._relationship_to_edge(rel)) is not None
        ]
        nodes = self._unique_nodes(
            list(record["first_nodes"]) + list(record["second_nodes"])
        )

        return {
            "paper": self._paper_properties(record["p"]),
            "edges": first_edges + second_edges,
            "nodes": nodes,
        }

    @staticmethod
    def _relationship_to_edge(relationship) -> dict | None:
        """Serialize a Neo4j relationship into source/target dictionaries."""
        edge_type = getattr(relationship, "type", type(relationship).__name__)
        if callable(edge_type):
            edge_type = edge_type()
        if edge_type not in _ALLOWED_RELATION_TYPES:
            return None
        return {
            "type": edge_type,
            "source": GraphStore._node_properties(relationship.start_node),
            "target": GraphStore._node_properties(relationship.end_node),
        }

    @staticmethod
    def _serialize_edge_target(edge: dict) -> dict | None:
        """Serialize a subgraph target and annotate Method nodes."""
        target_node = edge.get("target")
        if target_node is None:
            return None
        if hasattr(target_node, "items"):
            target = dict(target_node.items())
        elif isinstance(target_node, dict):
            target = dict(target_node)
        else:
            return None

        if edge.get("type") in _METHOD_EDGE_TYPES:
            target["paper_count"] = int(edge.get("paper_count") or 0)
        return target

    @staticmethod
    def _paper_properties(paper_node) -> dict:
        """Deserialize Paper properties into their API representation."""
        return GraphStore._node_properties(paper_node)

    @staticmethod
    def _node_properties(node) -> dict:
        """Deserialize node properties into their API representation."""
        properties = dict(node.items())
        if "paper_id" not in properties:
            return properties
        properties["method_improvements"] = (
            GraphStore._deserialize_method_improvements(
                properties.get("method_improvements", [])
            )
        )
        return properties

    @staticmethod
    def _deserialize_method_improvements(value: object) -> list[dict]:
        """Decode the JSON property used to persist method improvements."""
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                return []
        if not isinstance(value, list):
            return []
        return GraphStore._normalize_improvements(
            [item for item in value if isinstance(item, dict)]
        )

    @staticmethod
    def _unique_nodes(nodes) -> list[dict]:
        """Deduplicate node dictionaries while preserving order."""
        unique: dict[str, dict] = {}
        for node in nodes:
            if node is None:
                continue
            properties = GraphStore._node_properties(node)
            key = repr(sorted(properties.items(), key=lambda item: item[0]))
            unique[key] = properties
        return list(unique.values())

    # -- Paper and direction search -------------------------------------------

    async def search_by_direction(
        self,
        direction: str,
        limit: int = 20,
    ) -> list[dict]:
        """Find papers belonging to a given direction."""
        async with self._driver.session() as session:
            result = await session.run(
                f"""
                MATCH (p:{NodeLabel.PAPER})
                    -[:{RelationType.BELONGS_TO}]->
                    (d:{NodeLabel.DIRECTION} {{name: $name}})
                RETURN p
                ORDER BY p.year DESC
                LIMIT $limit
                """,
                name=direction,
                limit=limit,
            )
            records = await result.data()
        return [dict(record["p"].items()) for record in records]

    async def list_papers(self) -> list[dict]:
        """List graph papers with nested tags for the papers API."""
        async with self._driver.session() as session:
            result = await session.run(
                f"""
                MATCH (p:{NodeLabel.PAPER})
                RETURN p
                ORDER BY p.title
                """
            )
            records = await result.data()
        return [
            self._paper_with_tags(dict(record["p"].items()))
            for record in records
        ]

    @staticmethod
    def _paper_with_tags(properties: dict) -> dict:
        data = dict(properties)
        improvements = GraphStore._deserialize_method_improvements(
            data.get("method_improvements", [])
        )
        data["method_improvements"] = improvements

        tags = TagSet(
            directions=deduplicate_names(
                GraphStore._string_list(data.get("directions", [])),
                "direction",
                MAX_DIRECTIONS,
            ),
            proposed_methods=deduplicate_names(
                GraphStore._string_list(data.get("proposed_methods", [])),
                "method",
                MAX_PROPOSED_METHODS,
            ),
            compared_methods=deduplicate_names(
                GraphStore._string_list(data.get("compared_methods", [])),
                "method",
                MAX_COMPARED_METHODS,
            ),
            datasets=GraphStore._string_list(data.get("datasets", [])),
            innovations=GraphStore._string_list(data.get("innovations", [])),
            result_summaries=GraphStore._string_list(
                data.get("result_summaries", [])
            ),
            raw_keywords=GraphStore._string_list(
                data.get("raw_keywords", [])
            ),
            method_improvements=[
                item for item in improvements if isinstance(item, dict)
            ],
        )
        data["tags"] = tags.model_dump()
        return data

    @staticmethod
    def _string_list(value: object) -> list[str]:
        if not isinstance(value, list):
            return []
        return [
            item.strip()
            for item in value
            if isinstance(item, str) and item.strip()
        ]

    async def find_paper_by_dedup_key(self, dedup_key: str) -> dict | None:
        """Return an existing paper matching a dedup key or paper id."""
        if not dedup_key:
            return None
        async with self._driver.session() as session:
            result = await session.run(
                f"""
                MATCH (p:{NodeLabel.PAPER})
                WHERE p.dedup_key = $dedup_key OR p.paper_id = $dedup_key
                RETURN p
                LIMIT 1
                """,
                dedup_key=dedup_key,
            )
            record = await result.single()
        if record is None:
            return None
        return dict(record["p"].items())

    async def create_relationship(
        self,
        relation_type: str,
        source_type: str,
        source_id: str,
        target_type: str,
        target_name: str,
    ) -> dict:
        """Create one whitelisted graph relationship.

        Source nodes must already exist. Direction and Method targets are
        merged by name so the approved tool can attach new research concepts.
        """
        rule = _RELATION_RULES.get(relation_type)
        if rule is None:
            raise ValueError(f"unsupported relation type: {relation_type}")
        expected_source, source_key, expected_target, target_key = rule
        if source_type != expected_source or target_type != expected_target:
            raise ValueError(
                f"{relation_type} requires "
                f"{expected_source} -> {expected_target}"
            )
        if not source_id.strip() or not target_name.strip():
            raise ValueError("source_id and target_name must not be empty")

        query = f"""
            MATCH (source:{source_type} {{{source_key}: $source_id}})
            MERGE (target:{target_type} {{{target_key}: $target_name}})
            MERGE (source)-[r:{relation_type}]->(target)
            RETURN source, target, type(r) AS relation_type
        """
        async with self._driver.session() as session:
            result = await session.run(
                query,
                source_id=source_id.strip(),
                target_name=target_name.strip(),
            )
            record = await result.single()
        if record is None:
            raise ValueError("source node was not found")
        return {
            "relation_type": record["relation_type"],
            "source": self._node_properties(record["source"]),
            "target": self._node_properties(record["target"]),
        }


# Module-level singleton
graph_store = GraphStore()
