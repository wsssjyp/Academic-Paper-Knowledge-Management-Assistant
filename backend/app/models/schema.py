"""Knowledge graph schema definitions for Neo4j."""

from enum import StrEnum


class NodeLabel(StrEnum):
    """Labels for Neo4j nodes."""

    PAPER = "Paper"
    DIRECTION = "Direction"
    METHOD = "Method"


class RelationType(StrEnum):
    """Relationship types for Neo4j edges."""

    BELONGS_TO = "BELONGS_TO"
    PROPOSES = "PROPOSES"
    COMPARES_WITH = "COMPARES_WITH"
    IMPROVES_ON = "IMPROVES_ON"
