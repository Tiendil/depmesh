from __future__ import annotations

from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import PathInput, ProjectPathId, normalize_path

from depmesh.discovery import errors
from depmesh.discovery.entities import QueryResult, Relation
from depmesh.discovery.rules import evaluate_rule
from depmesh.domain.entities import ArtifactId, Dependency, RelationId
from depmesh.filesets import FilesetDiscovery, file_state


@unwrap_to_error
def query_fileset_dependencies(
    discovery: FilesetDiscovery,
    relations: tuple[Relation, ...],
    artifact: ArtifactId,
    *,
    relation_ids: set[RelationId] | None = None,
    cwd: PathInput | None = None,
) -> Result[QueryResult]:
    """Query a single artifact supplied as an identifier or filesystem path.

    None selects every declared direction. An explicit set selects exactly those IDs.
    """
    known_ids = {relation_id for relation in relations for relation_id in (relation.id, relation.reverse_id)}
    selected_ids = known_ids if relation_ids is None else relation_ids
    unknown_ids = selected_ids - known_ids
    if unknown_ids:
        return Err([errors.UnknownRelationFilter(relation=min(unknown_ids))])

    identity = normalize_path(artifact, project_config.get().project_dir, cwd=cwd).unwrap()
    return query_identity_dependencies(discovery, relations, identity, relation_ids=selected_ids)


@unwrap_to_error
def query_identity_dependencies(
    discovery: FilesetDiscovery,
    relations: tuple[Relation, ...],
    identity: ProjectPathId,
    *,
    relation_ids: set[RelationId],
) -> Result[QueryResult]:
    """Evaluate a normalized project identity for the selected, validated relation directions."""
    relation_ids_by_file: dict[ProjectPathId, set[RelationId]] = {}

    for relation in relations:
        directions = ((relation.id, False), (relation.reverse_id, True))
        selected = [(name, reverse) for name, reverse in directions if name in relation_ids]
        if not selected:
            continue
        for rule in relation.rules:
            with error_scope(rule.diagnostic_label(relation.id), environment=True):
                for relation_id, reverse in selected:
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
