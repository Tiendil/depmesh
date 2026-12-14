from __future__ import annotations

from collections.abc import Mapping, Sequence

from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import PathInput, ProjectPathId, normalize_path

from depmesh.discovery import errors
from depmesh.discovery.entities import QueryResult, Rule
from depmesh.discovery.rules import evaluate_rule
from depmesh.domain.entities import ArtifactId, Dependency, Relation, RelationDirection, RelationId
from depmesh.filesets import FilesetDiscovery, file_state


# Keep relation selection and mixed-path normalization inputs explicit.
@unwrap_to_error
def query_fileset_dependencies(  # noqa: CFQ002
    discovery: FilesetDiscovery,
    relations: tuple[Relation, ...],
    rules: tuple[Rule, ...],
    artifact: ArtifactId,
    *,
    relation_ids: set[RelationId] | None = None,
    cwd: PathInput | None = None,
) -> Result[QueryResult]:
    """Query a validated catalog and relation rules, returning dependencies with their file states.

    None selects every declared direction; an explicit set selects exactly those ids.
    """
    known_ids = {relation_id for relation in relations for relation_id in (relation.id, relation.reverse_id)}
    selected_ids = known_ids if relation_ids is None else relation_ids
    unknown_ids = selected_ids - known_ids
    if unknown_ids:
        return Err([errors.UnknownRelationFilter(relation=min(unknown_ids))])

    identity = normalize_path(str(artifact), project_config.get().project_dir, cwd=cwd).unwrap()
    relations_by_canonical_id = {relation.id: relation for relation in relations}
    relation_ids_by_file: dict[ProjectPathId, set[RelationId]] = {}

    for index, rule in enumerate(rules, start=1):
        relation = relations_by_canonical_id[rule.relation]
        with error_scope(f"rule {index} (`{rule.relation}`)", environment=True):
            for relation_id, reverse in ((relation.id, False), (relation.reverse_id, True)):
                if relation_id not in selected_ids:
                    continue
                filenames = evaluate_rule(discovery, rule, identity, reverse=reverse).unwrap()
                for filename in filenames:
                    relation_ids_by_file.setdefault(filename, set()).add(relation_id)

    dependencies: list[Dependency] = []
    for filename, matched_relation_ids in sorted(relation_ids_by_file.items()):
        state = file_state(filename).unwrap()
        if state is not None:
            dependencies.extend(
                Dependency(relation=relation_id, artifact=ArtifactId(filename), state=state)
                for relation_id in matched_relation_ids
            )

    return Ok(QueryResult(dependencies=tuple(sorted(dependencies, key=lambda item: (item.relation, item.artifact)))))


@unwrap_to_error
def normalize_input_artifacts(
    artifacts: list[ArtifactId],
    *,
    cwd: PathInput | None = None,
) -> Result[list[ArtifactId]]:
    """Normalize artifact arguments against the active project and invocation directory."""
    root = project_config.get().project_dir
    return Ok(
        sorted(
            {
                ArtifactId(
                    normalize_path(
                        str(artifact),
                        root,
                        cwd=cwd,
                    ).unwrap()
                )
                for artifact in artifacts
            }
        )
    )


def selected_relation_ids(
    directions_by_id: Mapping[RelationId, RelationDirection],
    relation_filters: Sequence[str] | None,
) -> Result[set[RelationId]]:
    if not relation_filters:
        return Ok(set(directions_by_id))

    selected: set[RelationId] = set()

    for relation_filter in relation_filters:
        if relation_filter in directions_by_id:
            selected.add(directions_by_id[RelationId(relation_filter)].id)
            continue

        return Err([errors.UnknownRelationFilter(relation=relation_filter)])

    return Ok(selected)
