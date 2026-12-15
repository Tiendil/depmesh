from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, ClassVar

from llm_tool_cli.core.result import Err, Ok, Result
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches
from depmesh.filesets.entities import (
    BindingAvailability,
    BindingGuarantee,
    BindingName,
    BindingSource,
    StructuralSelectorKey,
)
from depmesh.filesets.selections.base import Evaluation, SelectionValidationContext, SetOperation

if TYPE_CHECKING:
    from depmesh.filesets.discovery import FilesetDiscovery
    from depmesh.filesets.matching import FilesetMatcher
    from depmesh.filesets.selections import SelectionExpression


class DifferenceSelection(SetOperation):
    operand_field: ClassVar[str] = "difference"

    include: SelectionExpression
    exclude: SelectionExpression

    def discovery_steps(
        self, discovery: FilesetDiscovery, relevant: frozenset[BindingName]
    ) -> Evaluation[SelectionMatches]:
        comparison = frozenset(self.exclude.binding_availability())
        inclusion = yield from self.include.discovery_steps(discovery, relevant | comparison)
        exclusion = yield from self.exclude.discovery_steps(discovery, comparison)
        matches = inclusion.subtract(exclusion).project(relevant)
        return self._match_missing(discovery.matcher, relevant, matches, inclusion.missing_filenames).unwrap()

    def match_steps(
        self,
        matcher: FilesetMatcher,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Evaluation[Bindings | None]:
        comparison = frozenset(self.exclude.binding_availability())
        inclusion = yield from self.include.match_steps(matcher, identity, relevant | comparison)
        exclusion = yield from self.exclude.match_steps(matcher, identity, comparison)
        if inclusion is None:
            return None
        if exclusion is not None and inclusion.is_compatible(exclusion):
            return None
        return inclusion.project(relevant)

    def binding_availability(self) -> BindingAvailability:
        return self.include.binding_availability()

    def binding_sources(self) -> Iterator[BindingSource]:
        return self.include.binding_sources()

    def children(self) -> tuple[SelectionExpression, ...]:
        return self.include, self.exclude

    def comparison_key(self) -> StructuralSelectorKey:
        return self._structural_key(self.include.comparison_key(), self.exclude.comparison_key())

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
