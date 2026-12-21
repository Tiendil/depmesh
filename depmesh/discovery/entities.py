from __future__ import annotations

from itertools import groupby
from typing import Annotated, NamedTuple, NewType

import pydantic
from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.paths import ProjectPathId

from depmesh.domain.entities import Dependency, RelationDescription, RelationId
from depmesh.filesets import SelectionExpression

RuleExpressionText = NewType("RuleExpressionText", str)
type DependencyMatches = dict[ProjectPathId, set[RelationId]]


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


class RelationPair(NamedTuple):
    """The canonical endpoints of a pair within one relation."""

    source: ProjectPathId
    target: ProjectPathId


class QueryResult(BaseEntity):
    dependencies: tuple[Dependency, ...]

    @pydantic.field_validator("dependencies")
    @classmethod
    def canonical_dependencies(cls, dependencies: tuple[Dependency, ...]) -> tuple[Dependency, ...]:
        """Order by relation and artifact, keeping the last occurrence of each pair."""
        by_key = {(dependency.relation, dependency.artifact): dependency for dependency in dependencies}
        return tuple(by_key[key] for key in sorted(by_key))

    def grouped_by_relation_id(self) -> dict[RelationId, list[Dependency]]:
        groups = groupby(self.dependencies, key=lambda dependency: dependency.relation)
        return {relation_id: list(group) for relation_id, group in groups}
