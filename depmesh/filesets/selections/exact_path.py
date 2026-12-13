from __future__ import annotations

from typing import TYPE_CHECKING

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches, SelectionPartition
from depmesh.filesets.context import file_state
from depmesh.filesets.entities import BindingAvailability, BindingName, FileStates
from depmesh.filesets.selections.base import Selection, SelectionValidationContext

if TYPE_CHECKING:
    from depmesh.filesets.context import SelectionContext


class ExactPathSelection(Selection):
    path: ProjectPathId

    @unwrap_to_error
    def discover_matches(
        self, context: SelectionContext, relevant: frozenset[BindingName]
    ) -> Result[SelectionMatches]:
        state = file_state(self.path).unwrap()
        if state is None:
            return Ok(SelectionMatches())
        partition = SelectionPartition(bindings=Bindings(), files=FileStates.for_file(self.path, state))
        return Ok(SelectionMatches(partitions=(partition,)))

    def match(
        self,
        context: SelectionContext,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        return Ok(Bindings() if identity == self.path else None)

    def binding_availability(self) -> BindingAvailability:
        return {}

    def _validate_self(self, context: SelectionValidationContext) -> Result[None]:
        if context.in_fileset:
            return Ok(None)
        return Err([errors.InvalidSelection(reason="physical selections are not allowed in rules")])
