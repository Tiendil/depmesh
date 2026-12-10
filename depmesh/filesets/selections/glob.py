from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

import pydantic
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import FileGlobPattern, glob_capture_names, match_glob

from depmesh.filesets import errors
from depmesh.filesets.bindings import restrict_bindings
from depmesh.filesets.entities import BindingAvailability, BindingGuarantee, BindingName, Bindings, BindingText
from depmesh.filesets.selections.base import Selection, SelectionValidationContext

if TYPE_CHECKING:
    from depmesh.filesets.matching import MatchContext


class GlobSelection(Selection):
    pattern: Annotated[FileGlobPattern, pydantic.StringConstraints(strict=True, strip_whitespace=False, min_length=1)]

    @pydantic.field_validator("pattern")
    @classmethod
    def validate_pattern(cls, value: FileGlobPattern) -> FileGlobPattern:
        names = glob_capture_names(value)
        if names.is_err():
            raise ValueError("; ".join(error.format_message() for error in names.unwrap_err()))
        return value

    @unwrap_to_error
    def match(
        self,
        context: MatchContext,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        captures = match_glob(context.identity, self.pattern, context.root).unwrap()
        if captures is None:
            return Ok(None)
        bindings = {BindingName(name): BindingText(value) for name, value in captures.items()}
        return Ok(restrict_bindings(bindings, relevant))

    def binding_availability(self) -> BindingAvailability:
        return {BindingName(name): BindingGuarantee.guaranteed for name in glob_capture_names(self.pattern).unwrap()}

    def _validate_self(self, context: SelectionValidationContext) -> Result[None]:
        if context.in_fileset:
            return Ok(None)
        return Err(
            [errors.InvalidSelection(context=context.location, reason="physical selections are not allowed in rules")]
        )
