"""Neo4j graph database operations."""

import logging

from neo4j import AsyncGraphDatabase, AsyncManagedTransaction

from app.config import settings
from app.models.paper import ParsedPaper, TagSet
from app.models.schema import NodeLabel, RelationType

logger = logging.getLogger(__name__)


class GraphStore:
    """Manages Neo4j graph operations for paper knowledge graph."""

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
        """Create uniqueness constraints and indexes for all node labels."""
        constraints = [
            f"CREATE CONSTRAINT IF NOT EXISTS FOR (p:{NodeLabel.PAPER}) REQUIRE p.paper_id IS UNIQUE",
            f"CREATE CONSTRAINT IF NOT EXISTS FOR (d:{NodeLabel.DIRECTION}) REQUIRE d.name IS UNIQUE",
            f"CREATE CONSTRAINT IF NOT EXISTS FOR (m:{NodeLabel.METHOD}) REQUIRE m.name IS UNIQUE",
            f"CREATE CONSTRAINT IF NOT EXISTS FOR (d:{NodeLabel.DATASET}) REQUIRE d.name IS UNIQUE",
        ]
        async with self._driver.session() as session:
            for stmt in constraints:
                try:
                    await session.run(stmt)
                except Exception as exc:
                    logger.warning("Constraint statement failed (may already exist): %s", exc)
        logger.info("Graph schema initialized")

    # -- Paper creation --------------------------------------------------------

    async def create_paper(self, paper: ParsedPaper, tags: TagSet) -> None:
        """Create or merge a Paper node and all related nodes/relationships."""
        async with self._driver.session() as session:
            await session.execute_write(self._create_paper_tx, paper, tags)
        logger.info("Paper %s written to Neo4j", paper.paper_id)

    @staticmethod
    async def _create_paper_tx(tx: AsyncManagedTransaction, paper: ParsedPaper, tags: TagSet) -> None:
        # 1. Merge Paper node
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
                p.file_hash = $file_hash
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
        )

        # 2. Merge Direction nodes and BELONGS_TO relationships
        for direction in tags.directions:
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

        # 3. Merge Method nodes and PROPOSES relationships
        for method in tags.proposed_methods:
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

        # 4. Merge compared Method nodes and COMPARES_WITH relationships
        for method in tags.compared_methods:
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

        # 5. Merge Dataset nodes and EVALUATED_ON relationships
        for dataset in tags.datasets:
            await tx.run(
                f"""
                MERGE (d:{NodeLabel.DATASET} {{name: $name}})
                WITH d
                MATCH (p:{NodeLabel.PAPER} {{paper_id: $paper_id}})
                MERGE (p)-[:{RelationType.EVALUATED_ON}]->(d)
                """,
                name=dataset,
                paper_id=paper.paper_id,
            )

        # 6. Create Innovation nodes and HAS_INNOVATION relationships
        for innovation in tags.innovations:
            await tx.run(
                f"""
                CREATE (i:{NodeLabel.INNOVATION} {{summary: $summary}})
                WITH i
                MATCH (p:{NodeLabel.PAPER} {{paper_id: $paper_id}})
                CREATE (p)-[:{RelationType.HAS_INNOVATION}]->(i)
                """,
                summary=innovation,
                paper_id=paper.paper_id,
            )

        # 7. Create Result nodes and ACHIEVES + ON_DATASET relationships
        for result in tags.results:
            metric_name = result.get("metric_name", "")
            value = result.get("value", "")
            dataset = result.get("dataset", "")
            if not metric_name or not value:
                continue
            await tx.run(
                f"""
                CREATE (r:{NodeLabel.RESULT} {{metric_name: $metric_name, value: $value}})
                WITH r
                MATCH (p:{NodeLabel.PAPER} {{paper_id: $paper_id}})
                CREATE (p)-[:{RelationType.ACHIEVES}]->(r)
                WITH r
                MERGE (d:{NodeLabel.DATASET} {{name: $dataset}})
                CREATE (r)-[:{RelationType.ON_DATASET}]->(d)
                """,
                metric_name=metric_name,
                value=value,
                dataset=dataset,
                paper_id=paper.paper_id,
            )

        # 8. Create IMPROVES_ON relationships between methods
        for imp in tags.method_improvements:
            improved = imp.get("improved_method", "")
            baseline = imp.get("baseline_method", "")
            if not improved or not baseline:
                continue
            await tx.run(
                f"""
                MERGE (m1:{NodeLabel.METHOD} {{name: $improved}})
                MERGE (m2:{NodeLabel.METHOD} {{name: $baseline}})
                MERGE (m1)-[:{RelationType.IMPROVES_ON}]->(m2)
                """,
                improved=improved,
                baseline=baseline,
            )

    # -- Subgraph retrieval ----------------------------------------------------

    async def get_paper_subgraph(self, paper_id: str) -> dict:
        """Return the 1-hop subgraph around a paper as a JSON-serializable dict."""
        async with self._driver.session() as session:
            result = await session.run(
                f"""
                MATCH (p:{NodeLabel.PAPER} {{paper_id: $paper_id}})
                OPTIONAL MATCH (p)-[r]->(n)
                RETURN p, collect({{type: type(r), target: n}}) AS edges
                """,
                paper_id=paper_id,
            )
            record = await result.single()
        if record is None:
            return {"paper": None, "edges": []}

        paper_node = record["p"]
        return {
            "paper": dict(paper_node.items()),
            "edges": [
                {
                    "type": edge["type"],
                    "target": dict(edge["target"].items()),
                }
                for edge in record["edges"]
                if edge and edge.get("target") is not None
            ],
        }

    async def get_research_context(self, paper_id: str) -> dict:
        """Return direct and second-hop context useful for recommendations."""
        async with self._driver.session() as session:
            result = await session.run(
                f"""
                MATCH (p:{NodeLabel.PAPER} {{paper_id: $paper_id}})
                OPTIONAL MATCH (p)-[r1]->(n1)
                OPTIONAL MATCH (n1)-[r2]->(n2)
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
            self._relationship_to_edge(rel)
            for rel in record["first_edges"]
            if rel is not None
        ]
        second_edges = [
            self._relationship_to_edge(rel)
            for rel in record["second_edges"]
            if rel is not None
        ]
        nodes = self._unique_nodes(
            list(record["first_nodes"]) + list(record["second_nodes"])
        )

        return {
            "paper": dict(record["p"].items()),
            "edges": first_edges + second_edges,
            "nodes": nodes,
        }

    @staticmethod
    def _relationship_to_edge(relationship) -> dict:
        """Serialize a Neo4j relationship into source/target dictionaries."""
        edge_type = getattr(relationship, "type", type(relationship).__name__)
        if callable(edge_type):
            edge_type = edge_type()
        return {
            "type": edge_type,
            "source": dict(relationship.start_node.items()),
            "target": dict(relationship.end_node.items()),
        }

    @staticmethod
    def _unique_nodes(nodes) -> list[dict]:
        """Deduplicate node dictionaries while preserving order."""
        unique: dict[str, dict] = {}
        for node in nodes:
            if node is None:
                continue
            properties = dict(node.items())
            key = repr(sorted(properties.items(), key=lambda item: item[0]))
            unique[key] = properties
        return list(unique.values())

    # -- Direction search ------------------------------------------------------

    async def search_by_direction(self, direction: str, limit: int = 20) -> list[dict]:
        """Find papers belonging to a given direction."""
        async with self._driver.session() as session:
            result = await session.run(
                f"""
                MATCH (p:{NodeLabel.PAPER})-[:{RelationType.BELONGS_TO}]->(d:{NodeLabel.DIRECTION} {{name: $name}})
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
        """List all papers stored in the graph."""
        async with self._driver.session() as session:
            result = await session.run(
                f"""
                MATCH (p:{NodeLabel.PAPER})
                RETURN p
                ORDER BY p.title
                """
            )
            records = await result.data()
        return [dict(record["p"].items()) for record in records]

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


# Module-level singleton
graph_store = GraphStore()
