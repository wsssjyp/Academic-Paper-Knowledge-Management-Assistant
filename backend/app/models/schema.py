"""Knowledge graph schema definitions for Neo4j."""

from enum import StrEnum


class NodeLabel(StrEnum):
    """Labels for Neo4j nodes."""

    PAPER = "Paper"
    DIRECTION = "Direction"
    METHOD = "Method"
    DATASET = "Dataset"
    INNOVATION = "Innovation"
    RESULT = "Result"


class RelationType(StrEnum):
    """Relationship types for Neo4j edges."""

    BELONGS_TO = "BELONGS_TO"
    PROPOSES = "PROPOSES"
    COMPARES_WITH = "COMPARES_WITH"
    EVALUATED_ON = "EVALUATED_ON"
    HAS_INNOVATION = "HAS_INNOVATION"
    ACHIEVES = "ACHIEVES"
    ON_DATASET = "ON_DATASET"
    IMPROVES_ON = "IMPROVES_ON"
