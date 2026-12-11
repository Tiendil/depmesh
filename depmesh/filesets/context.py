from __future__ import annotations

import stat
from typing import NamedTuple

from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId, ProjectRootPath, resolve_project_path
from llm_tool_cli.paths.errors import PathResolutionFailed

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches
from depmesh.filesets.catalog import FilesetCatalog
from depmesh.filesets.entities import (
    DeclaredPropertyName,
    FilesetName,
    FilesetPartition,
    PropertyValue,
    ResolvedProperties,
)
from depmesh.filesets.properties import resolve_property_map

PropertyMapKey = tuple[tuple[DeclaredPropertyName, PropertyValue], ...]


# TODO: Simplify or remove SelectionContext once the configuration refactoring
# establishes an invocation-scoped validated fileset catalog, or an equivalent
# active catalog is available. For now, filesets can be evaluated independently
# of configuration loading, so the project root and catalog must be passed
# explicitly. Once the catalog is scoped, obtain it from that scope and the
# active project root from the shared project settings instead. Keep the file
# identity an explicit operation argument. Move the remaining evaluation
# operations to their owning interfaces so they no longer need to carry this temporary context.
class SelectionContext(NamedTuple):
    """Evaluate selections in a validated catalog."""

    root: ProjectRootPath
    catalog: FilesetCatalog

    def match_fileset(self, fileset: FilesetName, identity: ProjectPathId) -> Result[Bindings | None]:
        """Match a declared fileset without rendering its own properties."""
        with error_scope(f"fileset `{fileset}`", environment=True):
            return self.catalog.definitions[fileset].match(self, identity)

    @unwrap_to_error
    def resolve_fileset_properties(
        self, fileset: FilesetName, identity: ProjectPathId
    ) -> Result[ResolvedProperties | None]:
        """Resolve the properties of a member of a declared fileset."""
        with error_scope(f"fileset `{fileset}`", environment=True):
            definition = self.catalog.definitions[fileset]
            bindings = definition.match(self, identity).unwrap()
            if bindings is None:
                return Ok(None)
            with error_scope(f"file `{identity}`", environment=True):
                return resolve_property_map(self.root, definition.properties, bindings)

    def discover_fileset_matches(self, fileset: FilesetName) -> Result[SelectionMatches]:
        """Discover a declared fileset's matches without rendering its own properties."""
        with error_scope(f"fileset `{fileset}`", environment=True):
            return self.catalog.definitions[fileset].discover_matches(self)

    @unwrap_to_error
    def discover_fileset(self, fileset: FilesetName) -> Result[tuple[FilesetPartition, ...]]:
        """Resolve properties once per binding group and combine equal property maps."""
        with error_scope(f"fileset `{fileset}`", environment=True):
            definition = self.catalog.definitions[fileset]
            matches = definition.discover_matches(self).unwrap()
            groups: dict[PropertyMapKey, set[ProjectPathId]] = {}
            for partition in matches.partitions:
                with error_scope(f"file `{min(partition.filenames)}`", environment=True):
                    properties = resolve_property_map(self.root, definition.properties, partition.bindings).unwrap()
                groups.setdefault(tuple(sorted(properties.items())), set()).update(partition.filenames)

            return Ok(
                tuple(
                    FilesetPartition(fileset=fileset, properties=dict(key), filenames=frozenset(groups[key]))
                    for key in sorted(groups)
                )
            )

    def is_existing_file(self, identity: ProjectPathId) -> Result[bool]:
        """Check whether an identity represents an existing regular project file."""
        return is_eligible_file(self.root, identity, allow_missing=False)


def validate_known_fileset(catalog: FilesetCatalog, fileset: FilesetName) -> Result[None]:
    if fileset not in catalog.definitions:
        return Err([errors.UnknownFileset(fileset=fileset)])
    return Ok(None)


@unwrap_to_error
def is_eligible_file(root: ProjectRootPath, identity: ProjectPathId, *, allow_missing: bool) -> Result[bool]:
    """Check regular-file eligibility, optionally accepting prospective paths."""
    path = resolve_project_path(identity, root).unwrap()
    try:
        mode = path.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return Ok(allow_missing)
    except OSError as error:
        return Err([PathResolutionFailed(path=str(path), reason=str(error)).with_cause(error)])
    return Ok(stat.S_ISREG(mode))
