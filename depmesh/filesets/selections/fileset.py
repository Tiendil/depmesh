from __future__ import annotations

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches
from depmesh.filesets.context import fileset_cache
from depmesh.filesets.entities import BindingAvailability, BindingName, FilesetName, StructuralSelectorKey
from depmesh.filesets.selections.base import Selection, SelectionValidationContext


class FilesetSelection(Selection):
    fileset: FilesetName

    @unwrap_to_error
    def discover_matches(self, relevant: frozenset[BindingName]) -> Result[SelectionMatches]:
        matches = fileset_cache.get().discover_fileset_matches(self.fileset).unwrap()
        return Ok(matches.project(frozenset()))

    @unwrap_to_error
    def match(
        self,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        matched = fileset_cache.get().match_fileset(self.fileset, identity).unwrap()
        return Ok(Bindings({}) if matched is not None else None)

    def binding_availability(self) -> BindingAvailability:
        return {}

    def comparison_key(self) -> StructuralSelectorKey:
        return self._structural_key(self.fileset)

    def is_fixed_operand(self) -> bool:
        return True

    def referenced_filesets(self) -> frozenset[FilesetName]:
        return frozenset({self.fileset})

    def _validate_self(self, context: SelectionValidationContext) -> Result[None]:
        if self.fileset in context.fileset_names:
            return Ok(None)
        return Err([errors.UnknownFileset(fileset=self.fileset)])
