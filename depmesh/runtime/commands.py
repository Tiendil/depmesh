from __future__ import annotations

from collections.abc import Sequence

from llm_tool_cli.cli import errors as cli_errors
from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Result, unwrap_to_error
from llm_tool_cli.output import output
from llm_tool_cli.paths import PathInput, ProjectPathId, ProjectRootPath, resolve_project_root
from llm_tool_cli.paths.errors import InvalidProjectPath
from llm_tool_cli.protocol.logic_cells.base import LogicCell

from depmesh.discovery.entities import QueryResult
from depmesh.discovery.query import normalize_input_artifacts, query_fileset_dependencies, selected_relation_ids
from depmesh.domain.entities import ArtifactId, Dependency
from depmesh.filesets import SelectionContext
from depmesh.filesets.entities import FilesetName, ResolvedProperties
from depmesh.protocol.cells import DependenciesCell, fileset_cell, fileset_memberships_cell, relation_cells
from depmesh.workspace import Workspace


@unwrap_to_error
def dependencies(
    artifacts: list[ArtifactId],
    relation_filters: Sequence[str],
    *,
    workspace: Workspace,
    cwd: PathInput,
) -> Result[None]:
    project_dir = project_config.get().project_dir
    project_root = resolve_project_root(PathInput(project_dir)).unwrap()
    relation_ids = selected_relation_ids(workspace.relations_by_id, relation_filters).unwrap()
    dependencies: set[Dependency] = set()

    input_artifacts = _normalize_artifacts(project_root, artifacts, cwd=cwd).unwrap()
    context = SelectionContext(project_root, workspace.catalog)

    for artifact in input_artifacts:
        result = query_fileset_dependencies(
            context,
            workspace.relations,
            workspace.rules,
            artifact,
            relation_ids=relation_ids,
        ).unwrap()
        dependencies.update(result.dependencies)

    result = QueryResult(dependencies=tuple(sorted(dependencies, key=lambda item: (item.relation, item.dependency))))
    return output.get().emit([DependenciesCell(result=result, relations=tuple(workspace.relations_by_id.values()))])


def relations(*, workspace: Workspace) -> Result[None]:
    return output.get().emit(list(relation_cells(tuple(workspace.relations_by_id.values()))))


def list_filesets(*, workspace: Workspace) -> Result[None]:
    definitions = sorted(workspace.catalog.definitions.items())
    return output.get().emit([fileset_cell(name, definition.properties) for name, definition in definitions])


@unwrap_to_error
def inspect_fileset_memberships(artifacts: list[ArtifactId], *, workspace: Workspace, cwd: PathInput) -> Result[None]:
    catalog = workspace.catalog
    fileset_names = sorted(catalog.definitions)
    project_root = resolve_project_root(PathInput(project_config.get().project_dir)).unwrap()
    context = SelectionContext(project_root, catalog)
    input_artifacts = _normalize_artifacts(project_root, artifacts, cwd=cwd).unwrap()
    cells: list[LogicCell] = []
    for artifact in input_artifacts:
        identity = ProjectPathId(artifact)
        state = context.file_state(identity).unwrap()
        if state is None:
            continue

        filesets: dict[FilesetName, ResolvedProperties] = {}
        with error_scope("fileset query", environment=True):
            for name in fileset_names:
                properties = context.resolve_fileset_properties(name, identity).unwrap()
                if properties is not None:
                    filesets[name] = properties
        if filesets:
            cells.append(fileset_memberships_cell(identity, state, filesets))

    return output.get().emit(cells)


def _normalize_artifacts(
    root: ProjectRootPath, artifacts: list[ArtifactId], *, cwd: PathInput
) -> Result[list[ArtifactId]]:
    return normalize_input_artifacts(root, artifacts, cwd=cwd).map_err(
        lambda failures: [
            (
                cli_errors.InvalidArguments(reason=error.format_message())
                if isinstance(error, InvalidProjectPath)
                else error
            )
            for error in failures
        ]
    )
