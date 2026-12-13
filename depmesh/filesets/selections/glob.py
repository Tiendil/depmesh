from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

import pydantic
from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import FileGlobPattern, ProjectPathId, enumerate_files, glob_capture_names, match_glob

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches, SelectionPartition
from depmesh.filesets.entities import BindingAvailability, BindingGuarantee, BindingName, BindingText, FileStates
from depmesh.filesets.selections.base import Selection, SelectionValidationContext

if TYPE_CHECKING:
    from depmesh.filesets.context import SelectionContext


class GlobSelection(Selection):
    pattern: Annotated[FileGlobPattern, pydantic.StringConstraints(strict=True, min_length=1)]

    @pydantic.field_validator("pattern")
    @classmethod
    def validate_pattern(cls, value: FileGlobPattern) -> FileGlobPattern:
        names = glob_capture_names(value)
        if names.is_err():
            raise ValueError("; ".join(error.format_message() for error in names.unwrap_err()))
        return value

    @unwrap_to_error
    def discover_matches(
        self, context: SelectionContext, relevant: frozenset[BindingName]
    ) -> Result[SelectionMatches]:
        filenames = enumerate_files(project_config.get().project_dir, self.pattern).unwrap()
        if not filenames:
            return Ok(SelectionMatches())
        if not relevant.intersection(self.binding_availability()):
            partition = SelectionPartition(bindings=Bindings(), files=FileStates(present_filenames=filenames))
            return Ok(SelectionMatches(partitions=(partition,)))

        partitions: list[SelectionPartition] = []
        for identity in sorted(filenames):
            bindings = self.match(context, identity, relevant).unwrap()
            if bindings is not None:
                partitions.append(
                    SelectionPartition(bindings=bindings, files=FileStates(present_filenames=(identity,)))
                )
        return Ok(SelectionMatches.from_partitions(partitions))

    @unwrap_to_error
    def match(
        self,
        context: SelectionContext,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        captures = match_glob(identity, self.pattern, project_config.get().project_dir).unwrap()
        if captures is None:
            return Ok(None)
        bindings = Bindings({BindingName(name): BindingText(value) for name, value in captures.items()})
        return Ok(bindings.project(relevant))

    def binding_availability(self) -> BindingAvailability:
        return {BindingName(name): BindingGuarantee.guaranteed for name in glob_capture_names(self.pattern).unwrap()}

    def _validate_self(self, context: SelectionValidationContext) -> Result[None]:
        if context.in_fileset:
            return Ok(None)
        return Err([errors.InvalidSelection(reason="physical selections are not allowed in rules")])
