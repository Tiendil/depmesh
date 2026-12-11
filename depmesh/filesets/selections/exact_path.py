from __future__ import annotations

from typing import TYPE_CHECKING

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches, SelectionPartition
from depmesh.filesets.entities import BindingAvailability, BindingName
from depmesh.filesets.selections.base import Selection, SelectionValidationContext

if TYPE_CHECKING:
    from depmesh.filesets.context import SelectionContext


class ExactPathSelection(Selection):
    path: ProjectPathId

    @unwrap_to_error
    def discover_matches(
        self, context: SelectionContext, relevant: frozenset[BindingName]
    ) -> Result[SelectionMatches]:
        if not context.is_existing_file(self.path).unwrap():
            return Ok(SelectionMatches())
        partition = SelectionPartition(bindings=Bindings(), filenames=frozenset({self.path}))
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
        return Err(
            [errors.InvalidSelection(context=context.location, reason="physical selections are not allowed in rules")]
        )
