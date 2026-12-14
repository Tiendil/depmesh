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

    def grouped_by_relation_id(self) -> dict[RelationId, list[Dependency]]:
        grouped: dict[RelationId, dict[ArtifactId, Dependency]] = {}

        for dependency in self.dependencies:
            grouped.setdefault(dependency.relation, {})[dependency.artifact] = dependency

        return {
            relation_id: [dependencies[artifact] for artifact in sorted(dependencies)]
            for relation_id, dependencies in sorted(grouped.items())
        }
