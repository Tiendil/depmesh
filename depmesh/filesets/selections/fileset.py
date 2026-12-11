from __future__ import annotations

from typing import TYPE_CHECKING

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches
from depmesh.filesets.entities import BindingAvailability, BindingName, FilesetName
from depmesh.filesets.selections.base import Selection, SelectionValidationContext

if TYPE_CHECKING:
    from depmesh.filesets.context import SelectionContext


class FilesetSelection(Selection):
    fileset: FilesetName

    @unwrap_to_error
    def discover_matches(
        self, context: SelectionContext, relevant: frozenset[BindingName]
    ) -> Result[SelectionMatches]:
        matches = context.discover_fileset_matches(self.fileset).unwrap()
        return Ok(matches.project(frozenset()))

    @unwrap_to_error
    def match(
        self,
        context: SelectionContext,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        matched = context.match_fileset(self.fileset, identity).unwrap()
        return Ok(Bindings() if matched is not None else None)

    def binding_availability(self) -> BindingAvailability:
        return {}

    def referenced_filesets(self) -> frozenset[FilesetName]:
        return frozenset({self.fileset})

    def _validate_self(self, context: SelectionValidationContext) -> Result[None]:
        if self.fileset in context.fileset_names:
            return Ok(None)
        return Err([errors.UnknownFileset(context=context.location, fileset=self.fileset)])
