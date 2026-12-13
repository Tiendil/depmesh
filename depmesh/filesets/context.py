from __future__ import annotations

import stat
from typing import TYPE_CHECKING, Final

from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId, resolve_project_path
from llm_tool_cli.paths.errors import PathResolutionFailed

from depmesh.domain.entities import FileState
from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches
from depmesh.filesets.entities import (
    DeclaredPropertyName,
    FilesetName,
    FilesetPartition,
    FileStates,
    PropertyValue,
    ResolvedProperties,
)
from depmesh.filesets.properties import resolve_property_map

if TYPE_CHECKING:
    from depmesh.filesets.catalog import FilesetCatalog

PropertyMapKey = tuple[tuple[DeclaredPropertyName, PropertyValue], ...]


class SelectionContext:
    """Evaluate selections in the active project and reuse discoveries within one operation."""

    __slots__ = ("catalog", "_fileset_matches", "_fileset_partitions")

    def __init__(self, catalog: FilesetCatalog) -> None:
        self.catalog: Final = catalog
        self._fileset_matches: dict[FilesetName, SelectionMatches] = {}
        self._fileset_partitions: dict[FilesetName, tuple[FilesetPartition, ...]] = {}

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
                return resolve_property_map(definition.properties, bindings)

    @unwrap_to_error
    def discover_fileset_matches(self, fileset: FilesetName) -> Result[SelectionMatches]:
        """Discover a declared fileset's matches without rendering its own properties."""
        if fileset not in self._fileset_matches:
            with error_scope(f"fileset `{fileset}`", environment=True):
                matches = self.catalog.definitions[fileset].discover_matches(self).unwrap()
                self._fileset_matches[fileset] = matches
        return Ok(self._fileset_matches[fileset])

    @unwrap_to_error
    def discover_fileset(self, fileset: FilesetName) -> Result[tuple[FilesetPartition, ...]]:
        """Resolve properties once per binding group and combine equal property maps."""
        if fileset in self._fileset_partitions:
            return Ok(self._fileset_partitions[fileset])

        matches = self.discover_fileset_matches(fileset).unwrap()
        with error_scope(f"fileset `{fileset}`", environment=True):
            definition = self.catalog.definitions[fileset]
            groups: dict[PropertyMapKey, list[FileStates]] = {}
            for partition in matches.partitions:
                with error_scope(f"file `{min(partition.files)}`", environment=True):
                    properties = resolve_property_map(definition.properties, partition.bindings).unwrap()
                groups.setdefault(tuple(sorted(properties.items())), []).append(partition.files)

            partitions = tuple(
                FilesetPartition(
                    fileset=fileset,
                    properties=dict(key),
                    files=FileStates.merge(collections),
                )
                for key, collections in sorted(groups.items())
            )
        self._fileset_partitions[fileset] = partitions
        return Ok(partitions)


def validate_known_fileset(catalog: FilesetCatalog, fileset: FilesetName) -> Result[None]:
    if fileset not in catalog.definitions:
        return Err([errors.UnknownFileset(fileset=fileset)])
    return Ok(None)


@unwrap_to_error
def file_state(identity: ProjectPathId) -> Result[FileState | None]:
    """Check a file in the active project, returning None for existing non-regular paths."""
    path = resolve_project_path(identity, project_config.get().project_dir).unwrap()
    try:
        mode = path.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return Ok(FileState.missing)
    except OSError as error:
        return Err([PathResolutionFailed(path=str(path), reason=str(error)).with_cause(error)])
    return Ok(FileState.present if stat.S_ISREG(mode) else None)
