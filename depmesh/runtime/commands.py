from __future__ import annotations

from collections.abc import Mapping, Sequence

from llm_tool_cli.cli import errors as cli_errors
from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.output import output
from llm_tool_cli.paths import PathInput, ProjectPathId, ProjectRootPath, normalize_path, resolve_project_root
from llm_tool_cli.paths.errors import InvalidProjectPath
from llm_tool_cli.protocol.logic_cells.base import LogicCell

from depmesh.checks import resolve_file_selections
from depmesh.checks.entities import CheckFileSelection, CheckName, ModeName
from depmesh.discovery.entities import DependencyMatches, Relation, RelationPair
from depmesh.discovery.errors import UnknownRelationFilter
from depmesh.discovery.query import (
    collect_dependency_matches,
    discover_relation_pairs,
    discover_relation_paths,
    resolve_dependency_matches,
)
from depmesh.domain.entities import ArtifactId, RelationDirection, RelationId
from depmesh.filesets import FilesetDiscovery, FilesetMatcher, file_state
from depmesh.filesets.entities import FilesetName, ResolvedProperties
from depmesh.protocol.cells import DependenciesCell, FilesetCell, FilesetMembershipsCell, relation_cells
from depmesh.workspace import Workspace, workspace

type PairsByCheck = dict[CheckName, frozenset[RelationPair]]


@unwrap_to_error
def dependencies(
    artifacts: list[ArtifactId],
    relation_filters: Sequence[RelationId],
    *,
    cwd: PathInput,
) -> Result[None]:
    compiled_workspace, root = _artifact_query_context().unwrap()
    relation_ids = selected_relation_ids(compiled_workspace.directions_by_id, relation_filters).unwrap()
    identities = normalize_input_artifacts(artifacts, root, cwd=cwd).unwrap()

    discovery = FilesetDiscovery()
    matches: DependencyMatches = {}
    for identity in identities:
        collect_dependency_matches(
            discovery, compiled_workspace.relations, identity, relation_ids=relation_ids, matches=matches
        ).unwrap()

    result = resolve_dependency_matches(matches).unwrap()
    return output.get().emit(
        [DependenciesCell(result=result, directions=tuple(compiled_workspace.directions_by_id.values()))]
    )


@unwrap_to_error
def resolve_check_selections(
    mode: ModeName,
    *,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
) -> Result[dict[CheckName, CheckFileSelection]]:
    """Resolve file selections for the requested mode and filters without discovering pairs."""
    modes = (
        workspace.get().select_check_modes(mode, check_names=check_names, relation_filters=relation_filters).unwrap()
    )
    return resolve_file_selections(modes)


@unwrap_to_error
def discover_pairs_by_checks(
    selections: Mapping[CheckName, CheckFileSelection],
) -> Result[PairsByCheck]:
    """Discover pairs in selection order for checks from the active workspace."""
    compiled_workspace = workspace.get()
    relations_by_id = {
        relation_id: relation
        for relation in compiled_workspace.relations
        for relation_id in (relation.id, relation.reverse_id)
    }

    discovery = FilesetDiscovery()
    pairs_by_check: PairsByCheck = {}
    for name, selection in selections.items():
        relation = relations_by_id[compiled_workspace.checks[name].relation]
        pairs_by_check[name] = discover_pairs_by_check(discovery, relation, selection).unwrap()
    return Ok(pairs_by_check)


@unwrap_to_error
def discover_pairs_by_check(
    discovery: FilesetDiscovery, relation: Relation, selection: CheckFileSelection
) -> Result[frozenset[RelationPair]]:
    """Discover canonical pairs for one check using its original file selection."""
    paths = selection.paths
    if paths is None:
        paths = discover_relation_paths(discovery, relation).unwrap()

    pairs = discover_relation_pairs(discovery, relation, paths).unwrap()
    return Ok(frozenset(pair for pair in pairs if selection.matches_pair(source=pair.source, target=pair.target)))


def relations() -> Result[None]:
    directions = tuple(workspace.get().directions_by_id.values())
    return output.get().emit(list(relation_cells(directions)))


def list_filesets() -> Result[None]:
    definitions = sorted(workspace.get().catalog.definitions.items())
    return output.get().emit(
        [FilesetCell(fileset=name, properties=definition.properties) for name, definition in definitions]
    )


@unwrap_to_error
def inspect_fileset_memberships(artifacts: list[ArtifactId], *, cwd: PathInput) -> Result[None]:
    compiled_workspace, root = _artifact_query_context().unwrap()
    identities = normalize_input_artifacts(artifacts, root, cwd=cwd).unwrap()
    fileset_names = sorted(compiled_workspace.catalog.definitions)
    matcher = FilesetMatcher()
    cells: list[LogicCell] = []
    for identity in identities:
        state = file_state(identity).unwrap()
        if state is None:
            continue

        memberships: dict[FilesetName, ResolvedProperties] = {}
        with error_scope("fileset query", environment=True):
            for name in fileset_names:
                properties = matcher.resolve_member_properties(name, identity).unwrap()
                if properties is not None:
                    memberships[name] = properties
        if memberships:
            cells.append(FilesetMembershipsCell(artifact=identity, state=state, memberships=memberships))

    return output.get().emit(cells)


@unwrap_to_error
def _artifact_query_context() -> Result[tuple[Workspace, ProjectRootPath]]:
    """Resolve the active project root before checking filters or artifact arguments."""
    compiled_workspace = workspace.get()
    root = resolve_project_root(project_config.get().project_dir).unwrap()
    return Ok((compiled_workspace, root))


@unwrap_to_error
def normalize_input_artifacts(
    artifacts: list[ArtifactId], root: ProjectRootPath, *, cwd: PathInput | None = None
) -> Result[list[ProjectPathId]]:
    """Resolve command arguments to distinct, sorted project identities."""
    identities: set[ProjectPathId] = set()
    for artifact in artifacts:
        normalized = normalize_path(artifact, root, cwd=cwd)
        if normalized.is_err(InvalidProjectPath):
            (error,) = normalized.unwrap_err()
            return Err([cli_errors.InvalidArguments(reason=error.format_message())])
        identities.add(normalized.unwrap())
    return Ok(sorted(identities))


def selected_relation_ids(
    directions_by_id: Mapping[RelationId, RelationDirection],
    relation_filters: Sequence[RelationId] | None,
) -> Result[set[RelationId]]:
    """Select all directions when the command supplies no filters."""
    if not relation_filters:
        return Ok(set(directions_by_id))

    selected: set[RelationId] = set()
    for relation_filter in relation_filters:
        direction = directions_by_id.get(relation_filter)
        if direction is None:
            return Err([UnknownRelationFilter(relation=relation_filter)])
        selected.add(direction.id)
    return Ok(selected)
