from __future__ import annotations

from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId, ProjectRootPath

from depmesh.filesets.bindings import Bindings
from depmesh.filesets.catalog import FilesetCatalog
from depmesh.filesets.context import SelectionContext, is_eligible_file, validate_known_fileset
from depmesh.filesets.entities import FilesetName, ResolvedProperties
from depmesh.filesets.selections import SelectionExpression


@error_scope("fileset query", environment=True)
@unwrap_to_error
def is_fileset_member(
    root: ProjectRootPath,
    catalog: FilesetCatalog,
    fileset: FilesetName,
    identity: ProjectPathId,
) -> Result[bool]:
    """Check membership in a validated catalog without evaluating the fileset's own property templates."""
    validate_known_fileset(catalog, fileset).unwrap()
    if not is_eligible_file(root, identity, allow_missing=True).unwrap():
        return Ok(False)
    return SelectionContext(root, catalog).match_fileset(fileset, identity).map(lambda bindings: bindings is not None)


@error_scope("fileset query", environment=True)
@unwrap_to_error
def resolve_fileset_properties(
    root: ProjectRootPath,
    catalog: FilesetCatalog,
    fileset: FilesetName,
    identity: ProjectPathId,
) -> Result[ResolvedProperties | None]:
    """Resolve a member of a validated catalog; None means it is not a member."""
    validate_known_fileset(catalog, fileset).unwrap()
    if not is_eligible_file(root, identity, allow_missing=True).unwrap():
        return Ok(None)
    return SelectionContext(root, catalog).resolve_fileset_properties(fileset, identity)


@error_scope("rule selection", environment=True)
@unwrap_to_error
def match_selection(
    root: ProjectRootPath,
    catalog: FilesetCatalog,
    selection: SelectionExpression,
    identity: ProjectPathId,
) -> Result[Bindings | None]:
    """Match a validated rule selection against one file, with all its bindings relevant."""
    if not is_eligible_file(root, identity, allow_missing=True).unwrap():
        return Ok(None)
    return selection.match(
        SelectionContext(root, catalog),
        identity,
        frozenset(selection.binding_availability()),
    )
