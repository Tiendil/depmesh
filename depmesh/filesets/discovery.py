from __future__ import annotations

from llm_tool_cli.core.result import Result, unwrap_to_error
from llm_tool_cli.paths import ProjectRootPath

from depmesh.filesets.bindings import SelectionMatches
from depmesh.filesets.catalog import FilesetCatalog
from depmesh.filesets.context import SelectionContext, validate_known_fileset
from depmesh.filesets.entities import FilesetName, FilesetPartition
from depmesh.filesets.selections import SelectionExpression


def discover_selection(
    root: ProjectRootPath,
    catalog: FilesetCatalog,
    selection: SelectionExpression,
) -> Result[SelectionMatches]:
    """Discover existing matches of a validated selection with all bindings relevant."""
    return selection.discover_matches(
        SelectionContext(root, catalog, scope=selection), frozenset(selection.binding_availability())
    )


@unwrap_to_error
def discover_fileset(
    root: ProjectRootPath,
    catalog: FilesetCatalog,
    fileset: FilesetName,
) -> Result[tuple[FilesetPartition, ...]]:
    """Discover existing members and group them by their complete resolved property maps."""
    validate_known_fileset(catalog, fileset).unwrap()
    return SelectionContext(root, catalog, scope=fileset).discover_fileset(fileset)
