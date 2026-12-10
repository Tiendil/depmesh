from __future__ import annotations

from typing import TYPE_CHECKING

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh.filesets import errors
from depmesh.filesets.bindings import merge_bindings, restrict_bindings
from depmesh.filesets.entities import BindingAvailability, BindingGuarantee, BindingName, Bindings
from depmesh.filesets.selections.base import Selection, SelectionValidationContext

if TYPE_CHECKING:
    from depmesh.filesets.matching import MatchContext
    from depmesh.filesets.selections import SelectionExpression


class DifferenceSelection(Selection):
    include: SelectionExpression
    exclude: SelectionExpression

    @unwrap_to_error
    def match(
        self,
        context: MatchContext,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        comparison = frozenset(self.exclude.binding_availability())
        inclusion = self.include.match(context, relevant | comparison).unwrap()
        exclusion = self.exclude.match(context, comparison).unwrap()
        if inclusion is None:
            return Ok(None)
        if exclusion is not None and merge_bindings((inclusion, exclusion)) is not None:
            return Ok(None)
        return Ok(restrict_bindings(inclusion, relevant))

    def binding_availability(self) -> BindingAvailability:
        return self.include.binding_availability()

    def children(self) -> tuple[SelectionExpression, ...]:
        return self.include, self.exclude

    def _validate_self(self, context: SelectionValidationContext) -> Result[None]:
        inclusion = self.include.binding_availability()
        unavailable = tuple(
            sorted(
                name
                for name in self.exclude.binding_availability()
                if inclusion.get(name) is not BindingGuarantee.guaranteed
            )
        )
        if not unavailable:
            return Ok(None)
        return Err([errors.InvalidExclusionBindings(context=context.location, bindings=unavailable)])
