from __future__ import annotations

from typing import TYPE_CHECKING

from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets.bindings import Bindings
from depmesh.filesets.context import file_state, validate_known_fileset
from depmesh.filesets.entities import FilesetName, ResolvedProperties
from depmesh.filesets.properties import resolve_property_map

if TYPE_CHECKING:
    from depmesh.filesets.selections import SelectionExpression


def match_fileset(fileset: FilesetName, identity: ProjectPathId) -> Result[Bindings | None]:
    """Match an eligible path in a declared fileset using its relevant bindings."""
    from depmesh.workspace import workspace

    with error_scope(f"fileset `{fileset}`", environment=True):
        return workspace.get().catalog.definitions[fileset].match(identity)


@unwrap_to_error
def resolve_member_properties(fileset: FilesetName, identity: ProjectPathId) -> Result[ResolvedProperties | None]:
    """Resolve a declared fileset's property map if the eligible path is a member."""
    from depmesh.workspace import workspace

    with error_scope(f"fileset `{fileset}`", environment=True):
        definition = workspace.get().catalog.definitions[fileset]
        bindings = definition.match(identity).unwrap()
        if bindings is None:
            return Ok(None)
        with error_scope(f"file `{identity}`", environment=True):
            return resolve_property_map(definition.properties, bindings)


@error_scope("fileset query", environment=True)
@unwrap_to_error
def is_fileset_member(
    fileset: FilesetName,
    identity: ProjectPathId,
) -> Result[bool]:
    """Check whether a path belongs to a named fileset in the active project.

    This check skips rendering the fileset's own property templates.
    """
    validate_known_fileset(fileset).unwrap()
    if file_state(identity).unwrap() is None:
        return Ok(False)
    return match_fileset(fileset, identity).map(lambda bindings: bindings is not None)


@error_scope("fileset query", environment=True)
@unwrap_to_error
def resolve_fileset_properties(
    fileset: FilesetName,
    identity: ProjectPathId,
) -> Result[ResolvedProperties | None]:
    """Resolve a member's properties in the active project.

    Return None for paths outside the fileset.
    """
    validate_known_fileset(fileset).unwrap()
    if file_state(identity).unwrap() is None:
        return Ok(None)
    return resolve_member_properties(fileset, identity)


@error_scope("rule selection", environment=True)
@unwrap_to_error
def match_selection(
    selection: SelectionExpression,
    identity: ProjectPathId,
) -> Result[Bindings | None]:
    """Match a validated rule selection against one file, with all its bindings relevant."""
    if file_state(identity).unwrap() is None:
        return Ok(None)
    return selection.match(identity, frozenset(selection.binding_availability()))
