from __future__ import annotations

from typing import TYPE_CHECKING

from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.domain.entities import FileState
from depmesh.filesets.bindings import Bindings
from depmesh.filesets.context import file_state
from depmesh.filesets.entities import FilesetName, ResolvedProperties
from depmesh.filesets.properties import resolve_property_map
from depmesh.filesets.selections.base import Evaluation, evaluate

if TYPE_CHECKING:
    from depmesh.filesets.selections import SelectionExpression


class FilesetMatcher:
    """Reuse single-path matches within one operation in the active workspace."""

    __slots__ = ("_matches", "_states")

    def __init__(self) -> None:
        self._matches: dict[tuple[FilesetName, ProjectPathId], Bindings | None] = {}
        self._states: dict[ProjectPathId, FileState | None] = {}

    @unwrap_to_error
    def file_state(self, identity: ProjectPathId) -> Result[FileState | None]:
        """Share successful path classifications within this discovery, including ineligible paths."""
        if identity not in self._states:
            self._states[identity] = file_state(identity).unwrap()
        return Ok(self._states[identity])

    def match_fileset(self, fileset: FilesetName, identity: ProjectPathId) -> Result[Bindings | None]:
        """Match an eligible path using the definition's own relevant bindings."""
        key = (fileset, identity)
        if key in self._matches:
            return Ok(self._matches[key])
        return evaluate(self.resolve(fileset, identity), lambda name: self.resolve(name, identity))

    def resolve(self, fileset: FilesetName, identity: ProjectPathId) -> Evaluation[Bindings | None]:
        """Cache a completed match or nonmatch for this identity."""
        key = (fileset, identity)
        if key not in self._matches:
            from depmesh.workspace import workspace

            with error_scope(f"fileset `{fileset}`", environment=True):
                definition = workspace.get().catalog.definitions[fileset]
                self._matches[key] = yield from definition.match_steps(self, identity)
        return self._matches[key]

    @unwrap_to_error
    def resolve_member_properties(
        self, fileset: FilesetName, identity: ProjectPathId
    ) -> Result[ResolvedProperties | None]:
        """Resolve a declared fileset's property map if the eligible path is a member."""
        bindings = self.match_fileset(fileset, identity).unwrap()
        if bindings is None:
            return Ok(None)

        from depmesh.workspace import workspace

        with (
            error_scope(f"fileset `{fileset}`", environment=True),
            error_scope(f"file `{identity}`", environment=True),
        ):
            definition = workspace.get().catalog.definitions[fileset]
            return resolve_property_map(definition.properties, bindings)

    @error_scope("rule selection", environment=True)
    @unwrap_to_error
    def match_selection(
        self,
        selection: SelectionExpression,
        identity: ProjectPathId,
    ) -> Result[Bindings | None]:
        """Match a validated rule selection against one file, with all its bindings relevant."""
        if self.file_state(identity).unwrap() is None:
            return Ok(None)
        return selection.match(self, identity, frozenset(selection.binding_availability()))
