from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

import pydantic
from llm_tool_cli.core.result import Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets.bindings import Bindings, SelectionMatches
from depmesh.filesets.entities import (
    BindingAvailability,
    BindingGuarantee,
    BindingName,
    StructuralSelectorKey,
)
from depmesh.filesets.selections.base import SetOperation

if TYPE_CHECKING:
    from depmesh.filesets.discovery import FilesetDiscovery
    from depmesh.filesets.matching import FilesetMatcher
    from depmesh.filesets.selections import SelectionExpression


class IntersectionSelection(SetOperation):
    operand_field: ClassVar[str] = "intersection"

    operands: tuple[SelectionExpression, ...] = pydantic.Field(min_length=1)

    @unwrap_to_error
    def discover_matches(
        self, discovery: FilesetDiscovery, relevant: frozenset[BindingName]
    ) -> Result[SelectionMatches]:
        operand_names = relevant | self.shared_binding_names()
        matches = [operand.discover_matches(discovery, operand_names).unwrap() for operand in self.operands]
        combined = matches[0]
        for other in matches[1:]:
            combined = combined.intersect(other)
        missing_filenames = frozenset(filename for match in matches for filename in match.missing_filenames)
        return self._match_missing(discovery.matcher, relevant, combined.project(relevant), missing_filenames)

    @unwrap_to_error
    def match(
        self,
        matcher: FilesetMatcher,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        operand_names = relevant | self.shared_binding_names()
        matches = [operand.match(matcher, identity, operand_names).unwrap() for operand in self.operands]
        successful = [bindings for bindings in matches if bindings is not None]
        if len(successful) != len(matches):
            return Ok(None)
        merged = Bindings().merge(*successful)
        return Ok(None if merged is None else merged.project(relevant))

    def shared_binding_names(self) -> frozenset[BindingName]:
        """Return binding names that can be supplied by more than one operand."""
        seen: set[BindingName] = set()
        shared: set[BindingName] = set()
        for operand in self.operands:
            names = operand.binding_availability().keys()
            shared.update(seen & names)
            seen.update(names)
        return frozenset(shared)

    def binding_availability(self) -> BindingAvailability:
        availability: dict[BindingName, BindingGuarantee] = {}
        for operand in self.operands:
            for name, guarantee in operand.binding_availability().items():
                if availability.get(name) is not BindingGuarantee.guaranteed:
                    availability[name] = guarantee
        return availability

    def children(self) -> tuple[SelectionExpression, ...]:
        return self.operands

    def comparison_key(self) -> StructuralSelectorKey:
        return self._structural_key(*sorted(operand.comparison_key() for operand in self.operands))
