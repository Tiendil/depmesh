from __future__ import annotations

from collections.abc import Sequence

from llm_tool_cli.cli import errors as cli_errors
from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.result import Result, unwrap_to_error
from llm_tool_cli.output import output
from llm_tool_cli.paths import PathInput, resolve_project_root
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.discovery.entities import QueryResult
from depmesh.discovery.query import normalize_input_artifacts, query_fileset_dependencies, selected_relation_ids
from depmesh.domain.entities import ArtifactId, Dependency
from depmesh.protocol.cells import DependenciesCell, relation_cells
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

    input_artifacts = (
        normalize_input_artifacts(project_root, artifacts, cwd=cwd)
        .map_err(
            lambda failures: [
                (
                    cli_errors.InvalidArguments(reason=error.format_message())
                    if isinstance(error, InvalidProjectPath)
                    else error
                )
                for error in failures
            ]
        )
        .unwrap()
    )

    for artifact in input_artifacts:
        result = query_fileset_dependencies(
            project_root,
            workspace.catalog,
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
