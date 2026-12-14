from __future__ import annotations

from typing import TYPE_CHECKING

from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Ok, Result, unwrap_to_error

from depmesh.filesets.bindings import SelectionMatches
from depmesh.filesets.context import validate_known_fileset
from depmesh.filesets.entities import DeclaredPropertyName, FilesetName, FilesetPartition, FileStates, PropertyValue
from depmesh.filesets.properties import resolve_property_map

if TYPE_CHECKING:
    from depmesh.filesets.selections import SelectionExpression

PropertyMapKey = tuple[tuple[DeclaredPropertyName, PropertyValue], ...]


class FilesetDiscovery:
    """Reuse discoveries within one operation in the active project and workspace."""

    __slots__ = ("_fileset_matches", "_fileset_partitions")

    def __init__(self) -> None:
        self._fileset_matches: dict[FilesetName, SelectionMatches] = {}
        self._fileset_partitions: dict[FilesetName, tuple[FilesetPartition, ...]] = {}

    @unwrap_to_error
    def discover_fileset_matches(self, fileset: FilesetName) -> Result[SelectionMatches]:
        """Discover a declared fileset's matches without rendering its own properties."""
        if fileset not in self._fileset_matches:
            from depmesh.workspace import workspace

            with error_scope(f"fileset `{fileset}`", environment=True):
                matches = workspace.get().catalog.definitions[fileset].discover_matches(self).unwrap()
                self._fileset_matches[fileset] = matches
        return Ok(self._fileset_matches[fileset])

    @unwrap_to_error
    def discover_fileset(self, fileset: FilesetName) -> Result[tuple[FilesetPartition, ...]]:
        """Resolve properties once per binding group and combine equal property maps."""
        if fileset in self._fileset_partitions:
            return Ok(self._fileset_partitions[fileset])

        from depmesh.workspace import workspace

        matches = self.discover_fileset_matches(fileset).unwrap()
        with error_scope(f"fileset `{fileset}`", environment=True):
            definition = workspace.get().catalog.definitions[fileset]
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


@error_scope("rule selection", environment=True)
def discover_selection(
    discovery: FilesetDiscovery,
    selection: SelectionExpression,
) -> Result[SelectionMatches]:
    """Discover matches of a validated selection with all bindings relevant."""
    return selection.discover_matches(discovery, frozenset(selection.binding_availability()))


@error_scope("fileset query", environment=True)
@unwrap_to_error
def discover_fileset(
    discovery: FilesetDiscovery,
    fileset: FilesetName,
) -> Result[tuple[FilesetPartition, ...]]:
    """Discover members in the active project and group them by their complete resolved property maps."""
    validate_known_fileset(fileset).unwrap()
    return discovery.discover_fileset(fileset)
