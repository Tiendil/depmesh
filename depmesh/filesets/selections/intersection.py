from __future__ import annotations

from typing import TYPE_CHECKING

import pydantic
from llm_tool_cli.core.result import Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets.bindings import Bindings, SelectionMatches
from depmesh.filesets.entities import BindingAvailability, BindingGuarantee, BindingName
from depmesh.filesets.selections.base import Selection

if TYPE_CHECKING:
    from depmesh.filesets.context import SelectionContext
    from depmesh.filesets.selections import SelectionExpression


class IntersectionSelection(Selection):
    operands: tuple[SelectionExpression, ...] = pydantic.Field(min_length=1)

    @unwrap_to_error
    def discover_matches(
        self, context: SelectionContext, relevant: frozenset[BindingName]
    ) -> Result[SelectionMatches]:
        operand_names = relevant | self.shared_binding_names()
        matches = [operand.discover_matches(context, operand_names).unwrap() for operand in self.operands]
        combined = matches[0]
        for other in matches[1:]:
            combined = combined.intersect(other)
        missing_filenames = frozenset(filename for match in matches for filename in match.missing_filenames)
        return self._match_missing(context, relevant, combined.project(relevant), missing_filenames)

    @unwrap_to_error
    def match(
        self,
        context: SelectionContext,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        operand_names = relevant | self.shared_binding_names()
        matches = [operand.match(context, identity, operand_names).unwrap() for operand in self.operands]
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
