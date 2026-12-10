from __future__ import annotations

import stat
from collections.abc import Iterable
from typing import NamedTuple

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId, ProjectRootPath, resolve_project_path
from llm_tool_cli.paths.errors import PathResolutionFailed

from depmesh.filesets import errors
from depmesh.filesets.catalog import FilesetCatalog
from depmesh.filesets.entities import Bindings, FilesetName, ResolvedProperties
from depmesh.filesets.properties import resolve_property_map
from depmesh.filesets.selections import SelectionExpression
from depmesh.filesets.validation import rule_selection_context


class MatchContext(NamedTuple):
    """Evaluate one eligible path in a validated catalog within a fileset or rule scope."""

    root: ProjectRootPath
    catalog: FilesetCatalog
    identity: ProjectPathId
    scope: FilesetName | SelectionExpression

    def match_fileset(self, fileset: FilesetName) -> Result[Bindings | None]:
        """Match a declared fileset without rendering its own properties."""
        definition = self.catalog.definitions[fileset]
        relevant = frozenset(name for template in definition.properties.values() for name, _ in template.references())
        return definition.selection.match(self._replace(scope=fileset), relevant)

    @unwrap_to_error
    def resolve_fileset_properties(self, fileset: FilesetName) -> Result[ResolvedProperties | None]:
        """Resolve the properties of a member of a declared fileset."""
        bindings = self.match_fileset(fileset).unwrap()
        if bindings is None:
            return Ok(None)
        return resolve_property_map(
            self.root, self.identity, fileset, self.catalog.definitions[fileset].properties, bindings
        )

    def agree_matches(self, matches: Iterable[Bindings | None]) -> Result[Bindings | None]:
        """Require successful alternatives to agree on their bindings."""
        first: Bindings | None = None
        for candidate in matches:
            if candidate is None:
                continue
            if first is None:
                first = candidate
            elif first != candidate:
                description = (
                    f"fileset `{self.scope}`" if isinstance(self.scope, str) else rule_selection_context(self.scope)
                )
                return Err(
                    [
                        errors.AmbiguousSelection(
                            identity=self.identity,
                            context=description,
                            first=dict(sorted(first.items())),
                            second=dict(sorted(candidate.items())),
                        )
                    ]
                )
        return Ok(first)


@unwrap_to_error
def is_fileset_member(
    root: ProjectRootPath,
    catalog: FilesetCatalog,
    fileset: FilesetName,
    identity: ProjectPathId,
) -> Result[bool]:
    """Check membership in a validated catalog without evaluating the fileset's own property templates."""
    _validate_known_fileset(catalog, fileset).unwrap()
    if not _is_eligible_file(root, identity).unwrap():
        return Ok(False)
    return (
        MatchContext(root, catalog, identity, scope=fileset)
        .match_fileset(fileset)
        .map(lambda bindings: bindings is not None)
    )


@unwrap_to_error
def resolve_fileset_properties(
    root: ProjectRootPath,
    catalog: FilesetCatalog,
    fileset: FilesetName,
    identity: ProjectPathId,
) -> Result[ResolvedProperties | None]:
    """Resolve a member of a validated catalog; None means it is not a member."""
    _validate_known_fileset(catalog, fileset).unwrap()
    if not _is_eligible_file(root, identity).unwrap():
        return Ok(None)
    return MatchContext(root, catalog, identity, scope=fileset).resolve_fileset_properties(fileset)


@unwrap_to_error
def match_selection(
    root: ProjectRootPath,
    catalog: FilesetCatalog,
    selection: SelectionExpression,
    identity: ProjectPathId,
) -> Result[Bindings | None]:
    """Match a validated rule selection against one file, with all its bindings relevant."""
    if not _is_eligible_file(root, identity).unwrap():
        return Ok(None)
    return selection.match(
        MatchContext(root, catalog, identity, scope=selection),
        frozenset(selection.binding_availability()),
    )


def _validate_known_fileset(catalog: FilesetCatalog, fileset: FilesetName) -> Result[None]:
    if fileset not in catalog.definitions:
        return Err([errors.UnknownFileset(context="fileset query", fileset=fileset)])
    return Ok(None)


@unwrap_to_error
def _is_eligible_file(root: ProjectRootPath, identity: ProjectPathId) -> Result[bool]:
    path = resolve_project_path(identity, root).unwrap()
    try:
        mode = path.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return Ok(True)
    except OSError as error:
        return Err([PathResolutionFailed(path=str(path), reason=str(error)).with_cause(error)])
    return Ok(stat.S_ISREG(mode))
