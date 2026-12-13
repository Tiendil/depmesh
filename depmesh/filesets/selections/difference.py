from __future__ import annotations

from typing import TYPE_CHECKING

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches
from depmesh.filesets.entities import BindingAvailability, BindingGuarantee, BindingName
from depmesh.filesets.selections.base import Selection, SelectionValidationContext

if TYPE_CHECKING:
    from depmesh.filesets.context import SelectionContext
    from depmesh.filesets.selections import SelectionExpression


class DifferenceSelection(Selection):
    include: SelectionExpression
    exclude: SelectionExpression

    @unwrap_to_error
    def discover_matches(
        self, context: SelectionContext, relevant: frozenset[BindingName]
    ) -> Result[SelectionMatches]:
        comparison = frozenset(self.exclude.binding_availability())
        inclusion = self.include.discover_matches(context, relevant | comparison).unwrap()
        exclusion = self.exclude.discover_matches(context, comparison).unwrap()
        matches = inclusion.subtract(exclusion).project(relevant)
        return self._match_missing(context, relevant, matches, inclusion.missing_filenames)

    @unwrap_to_error
    def match(
        self,
        context: SelectionContext,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        comparison = frozenset(self.exclude.binding_availability())
        inclusion = self.include.match(context, identity, relevant | comparison).unwrap()
        exclusion = self.exclude.match(context, identity, comparison).unwrap()
        if inclusion is None:
            return Ok(None)
        if exclusion is not None and inclusion.is_compatible(exclusion):
            return Ok(None)
        return Ok(inclusion.project(relevant))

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
        return Err([errors.InvalidExclusionBindings(bindings=unavailable)])
