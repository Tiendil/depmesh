from __future__ import annotations

from typing import Annotated, NewType

import pydantic
from llm_tool_cli.core.entities import BaseEntity

from depmesh.domain.entities import ArtifactId, Dependency, RelationDescription, RelationId
from depmesh.filesets import SelectionExpression

RuleExpressionText = NewType("RuleExpressionText", str)


class Rule(BaseEntity):
    """Two compiled selections and their original expression."""

    expression: Annotated[
        RuleExpressionText, pydantic.StringConstraints(strict=True, strip_whitespace=False, min_length=1)
    ]
    source: SelectionExpression
    target: SelectionExpression

    def diagnostic_label(self, relation_id: RelationId) -> str:
        return f"rule `{self.expression}` (`{relation_id}`)"


class Relation(BaseEntity):
    """A relation and the rules shared by its two query directions."""

    id: RelationId
    reverse_id: RelationId
    description: RelationDescription | None = None
    reverse_description: RelationDescription | None = None
    rules: tuple[Rule, ...] = ()

    @pydantic.model_validator(mode="after")
    def validate_distinct_ids(self) -> Relation:
        if self.id == self.reverse_id:
            raise ValueError(f"relation `{self.id}`: canonical and reverse relation ids must differ")
        return self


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
