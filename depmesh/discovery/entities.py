from __future__ import annotations

from llm_tool_cli.core.entities import BaseEntity

from depmesh.domain.entities import ArtifactId, Dependency, RelationId
from depmesh.filesets import SelectionExpression


class Rule(BaseEntity):
    """A canonical relation between two fileset selections."""

    relation: RelationId
    source: SelectionExpression
    target: SelectionExpression


class QueryResult(BaseEntity):
    dependencies: tuple[Dependency, ...]

    def grouped(self) -> dict[RelationId, list[ArtifactId]]:
        grouped: dict[RelationId, set[ArtifactId]] = {}

        for dependency in self.dependencies:
            grouped.setdefault(dependency.relation, set()).add(dependency.dependency)

        return {relation: sorted(dependencies) for relation, dependencies in sorted(grouped.items())}
