from __future__ import annotations

from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets.bindings import Bindings
from depmesh.filesets.context import SelectionContext, file_state, validate_known_fileset
from depmesh.filesets.entities import FilesetName, ResolvedProperties
from depmesh.filesets.selections import SelectionExpression


@error_scope("fileset query", environment=True)
@unwrap_to_error
def is_fileset_member(
    context: SelectionContext,
    fileset: FilesetName,
    identity: ProjectPathId,
) -> Result[bool]:
    """Check membership in the active project using the selection context.

    This check skips rendering the fileset's own property templates.
    """
    validate_known_fileset(fileset).unwrap()
    if file_state(identity).unwrap() is None:
        return Ok(False)
    return context.match_fileset(fileset, identity).map(lambda bindings: bindings is not None)


@error_scope("fileset query", environment=True)
@unwrap_to_error
def resolve_fileset_properties(
    context: SelectionContext,
    fileset: FilesetName,
    identity: ProjectPathId,
) -> Result[ResolvedProperties | None]:
    """Resolve a member's properties in the active project using the selection context.

    Return None for paths outside the fileset.
    """
    validate_known_fileset(fileset).unwrap()
    if file_state(identity).unwrap() is None:
        return Ok(None)
    return context.resolve_fileset_properties(fileset, identity)


@error_scope("rule selection", environment=True)
@unwrap_to_error
def match_selection(
    context: SelectionContext,
    selection: SelectionExpression,
    identity: ProjectPathId,
) -> Result[Bindings | None]:
    """Match a validated rule selection against one file, with all its bindings relevant."""
    if file_state(identity).unwrap() is None:
        return Ok(None)
    return selection.match(
        context,
        identity,
        frozenset(selection.binding_availability()),
    )
