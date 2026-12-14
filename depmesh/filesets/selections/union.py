from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

import pydantic
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets.bindings import Bindings, SelectionMatches, agree_matches
from depmesh.filesets.entities import (
    BindingAvailability,
    BindingGuarantee,
    BindingName,
    PhysicalSelectorOccurrence,
    SelectionLocation,
    StructuralSelectorKey,
)
from depmesh.filesets.selections.base import Selection

if TYPE_CHECKING:
    from depmesh.filesets.discovery import FilesetDiscovery
    from depmesh.filesets.selections import SelectionExpression


class UnionSelection(Selection):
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

    @unwrap_to_error
    def discover_matches(
        self, discovery: FilesetDiscovery, relevant: frozenset[BindingName]
    ) -> Result[SelectionMatches]:
        with error_scope("union", environment=True):
            matches = [alternative.discover_matches(discovery, relevant).unwrap() for alternative in self.alternatives]
            combined = SelectionMatches.union(matches).unwrap()
        return self._match_missing(relevant, combined, combined.missing_filenames)

    @error_scope("union", environment=True)
    @unwrap_to_error
    def match(
        self,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        matches = [alternative.match(identity, relevant).unwrap() for alternative in self.alternatives]
        return agree_matches(identity, matches)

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

    def physical_selectors(self, location: SelectionLocation) -> Iterator[PhysicalSelectorOccurrence]:
        return self._physical_selectors_in_children(location, "union")
