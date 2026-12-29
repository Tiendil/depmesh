from __future__ import annotations

from collections.abc import Iterator

from llm_tool_cli.core.result import Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets.bindings import Bindings, SelectionMatches
from depmesh.filesets.context import fileset_cache
from depmesh.filesets.entities import (
    BindingAvailability,
    BindingName,
    PhysicalSelectorKey,
    PhysicalSelectorOccurrence,
    SelectionLocation,
    SelectorStep,
    StructuralSelectorKey,
)
from depmesh.filesets.selections.base import Selection, SelectionValidationContext


class ExactPathSelection(Selection):
    path: ProjectPathId

    @unwrap_to_error
    def discover_matches(self, relevant: frozenset[BindingName]) -> Result[SelectionMatches]:
        state = fileset_cache.get().file_state(self.path).unwrap()
        if state is None:
            return Ok(SelectionMatches(()))
        return Ok(SelectionMatches.from_paths(frozenset((self.path,))))

    def match(
        self,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        return Ok(Bindings({}) if identity == self.path else None)

    def binding_availability(self) -> BindingAvailability:
        return {}

    def comparison_key(self) -> StructuralSelectorKey:
        return self._structural_key(self.path)

    def is_fixed_operand(self) -> bool:
        return True

    def physical_selectors(self, location: SelectionLocation) -> Iterator[PhysicalSelectorOccurrence]:
        yield PhysicalSelectorOccurrence(
            key=PhysicalSelectorKey(f"path:{self.path}"),
            location=location.add(SelectorStep(label="exact path", text=self.path)),
        )

    def _validate_self(self, context: SelectionValidationContext) -> Result[None]:
        return context.validate_physical_selection()
