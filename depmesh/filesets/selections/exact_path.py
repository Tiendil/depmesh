from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches, SelectionPartition
from depmesh.filesets.context import file_state
from depmesh.filesets.entities import (
    BindingAvailability,
    BindingName,
    FileStates,
    PhysicalSelectorKey,
    PhysicalSelectorOccurrence,
    SelectionLocation,
    SelectorStep,
    StructuralSelectorKey,
)
from depmesh.filesets.selections.base import Selection, SelectionValidationContext

if TYPE_CHECKING:
    from depmesh.filesets.discovery import FilesetDiscovery


class ExactPathSelection(Selection):
    path: ProjectPathId

    @unwrap_to_error
    def discover_matches(
        self, discovery: FilesetDiscovery, relevant: frozenset[BindingName]
    ) -> Result[SelectionMatches]:
        state = file_state(self.path).unwrap()
        if state is None:
            return Ok(SelectionMatches())
        partition = SelectionPartition(bindings=Bindings(), files=FileStates.for_file(self.path, state))
        return Ok(SelectionMatches(partitions=(partition,)))

    def match(
        self,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        return Ok(Bindings() if identity == self.path else None)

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
        if context.in_fileset:
            return Ok(None)
        return Err([errors.InvalidSelection(reason="physical selections are not allowed in rules")])
