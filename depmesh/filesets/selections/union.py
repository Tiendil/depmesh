from __future__ import annotations

from typing import TYPE_CHECKING

from llm_tool_cli.core.result import Result, unwrap_to_error

from depmesh.filesets.entities import BindingAvailability, BindingGuarantee, BindingName, Bindings
from depmesh.filesets.selections.base import Selection

if TYPE_CHECKING:
    from depmesh.filesets.matching import MatchContext
    from depmesh.filesets.selections import SelectionExpression


class UnionSelection(Selection):
    alternatives: tuple[SelectionExpression, ...]

    @unwrap_to_error
    def match(
        self,
        context: MatchContext,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        matches = [alternative.match(context, relevant).unwrap() for alternative in self.alternatives]
        return context.agree_matches(matches)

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
