from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

import pydantic
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets.bindings import Bindings, SelectionMatches, agree_matches
from depmesh.filesets.entities import (
    BindingAvailability,
    BindingGuarantee,
    BindingName,
    StructuralSelectorKey,
)
from depmesh.filesets.selections.base import Evaluation, SetOperation

if TYPE_CHECKING:
    from depmesh.filesets.discovery import FilesetDiscovery
    from depmesh.filesets.matching import FilesetMatcher
    from depmesh.filesets.selections import SelectionExpression


class UnionSelection(SetOperation):
    operand_field: ClassVar[str] = "union"

    alternatives: tuple[SelectionExpression, ...]

    @pydantic.model_validator(mode="after")
    def validate_distinct_operands(self) -> UnionSelection:
        """Reject equal immediate operands after selection normalization."""
        positions: dict[StructuralSelectorKey, int] = {}
        for index, alternative in enumerate(self.alternatives):
            key = alternative.comparison_key()
            if key in positions:
                raise ValueError(f"duplicate union operands at union[{positions[key]}] and union[{index}]")
            positions[key] = index
        return self

    def discovery_steps(
        self, discovery: FilesetDiscovery, relevant: frozenset[BindingName]
    ) -> Evaluation[SelectionMatches]:
        with error_scope("union", environment=True):
            matches = []
            for alternative in self.alternatives:
                matches.append((yield from alternative.discovery_steps(discovery, relevant)))
            combined = SelectionMatches.union(matches).unwrap()
        return self._match_missing(discovery.matcher, relevant, combined, combined.missing_filenames).unwrap()

    def match_steps(
        self,
        matcher: FilesetMatcher,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Evaluation[Bindings | None]:
        with error_scope("union", environment=True):
            matches = []
            for alternative in self.alternatives:
                matches.append((yield from alternative.match_steps(matcher, identity, relevant)))
            return agree_matches(identity, matches).unwrap()

    def binding_availability(self) -> BindingAvailability:
        availabilities = tuple(alternative.binding_availability() for alternative in self.alternatives)
        names = frozenset(name for availability in availabilities for name in availability)
        return {
            name: (
                BindingGuarantee.guaranteed
                if all(availability.get(name) is BindingGuarantee.guaranteed for availability in availabilities)
                else BindingGuarantee.possible
            )
            for name in names
        }

    def children(self) -> tuple[SelectionExpression, ...]:
        return self.alternatives

    def comparison_key(self) -> StructuralSelectorKey:
        return self._structural_key(*sorted(alternative.comparison_key() for alternative in self.alternatives))
