from __future__ import annotations

from typing import TYPE_CHECKING

from llm_tool_cli.core.result import Err, Ok, Result
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.entities import BindingAvailability, BindingName, Bindings
from depmesh.filesets.selections.base import Selection, SelectionValidationContext

if TYPE_CHECKING:
    from depmesh.filesets.matching import MatchContext


class ExactPathSelection(Selection):
    path: ProjectPathId

    def match(
        self,
        context: MatchContext,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        return Ok({} if context.identity == self.path else None)

    def binding_availability(self) -> BindingAvailability:
        return {}

    def _validate_self(self, context: SelectionValidationContext) -> Result[None]:
        if context.in_fileset:
            return Ok(None)
        return Err(
            [errors.InvalidSelection(context=context.location, reason="physical selections are not allowed in rules")]
        )
