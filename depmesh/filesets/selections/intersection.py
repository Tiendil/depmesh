from __future__ import annotations

from typing import TYPE_CHECKING

import pydantic
from llm_tool_cli.core.result import Ok, Result, unwrap_to_error

from depmesh.filesets.bindings import merge_bindings, restrict_bindings
from depmesh.filesets.entities import BindingAvailability, BindingGuarantee, BindingName, Bindings
from depmesh.filesets.selections.base import Selection

if TYPE_CHECKING:
    from depmesh.filesets.matching import MatchContext
    from depmesh.filesets.selections import SelectionExpression


class IntersectionSelection(Selection):
    operands: tuple[SelectionExpression, ...] = pydantic.Field(min_length=1)

    @unwrap_to_error
    def match(
        self,
        context: MatchContext,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        seen: set[BindingName] = set()
        shared: set[BindingName] = set()
        for operand in self.operands:
            names = operand.binding_availability().keys()
            shared.update(seen & names)
            seen.update(names)

        matches = [operand.match(context, relevant | shared).unwrap() for operand in self.operands]
        successful = [bindings for bindings in matches if bindings is not None]
        if len(successful) != len(matches):
            return Ok(None)
        merged = merge_bindings(successful)
        return Ok(None if merged is None else restrict_bindings(merged, relevant))

    def binding_availability(self) -> BindingAvailability:
        availability: dict[BindingName, BindingGuarantee] = {}
        for operand in self.operands:
            for name, guarantee in operand.binding_availability().items():
                if availability.get(name) is not BindingGuarantee.guaranteed:
                    availability[name] = guarantee
        return availability

    def children(self) -> tuple[SelectionExpression, ...]:
        return self.operands
