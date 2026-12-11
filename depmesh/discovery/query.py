from __future__ import annotations

from collections.abc import Mapping, Sequence

from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import PathInput, ProjectRootPath, normalize_path

from depmesh.discovery import errors
from depmesh.discovery.artifacts import EvaluationContext
from depmesh.discovery.entities import DependencyRule, QueryResult, Rule
from depmesh.discovery.rules import evaluate_rule
from depmesh.domain.entities import ArtifactId, Dependency, Relation, RelationId, RelationPair
from depmesh.filesets import FilesetCatalog


@unwrap_to_error
def query_dependencies(
    root: ProjectRootPath,
    relations_by_id: Mapping[RelationId, Relation],
    rules: tuple[DependencyRule, ...],
    artifact: ArtifactId,
    *,
    relation_ids: set[RelationId],
    cwd: PathInput | None = None,
) -> Result[QueryResult]:
    artifact = ArtifactId(
        normalize_path(
            str(artifact),
            root,
            cwd=cwd,
        ).unwrap()
    )
    dependencies: set[Dependency] = set()

    for rule in rules:
        if rule.relation not in relation_ids:
            continue

        captures = rule.input_predicate.match(artifact, root)
        if captures is None:
            continue

        relation = relations_by_id.get(rule.relation)
        if relation is None:
            continue

        for dependency in _evaluate_rule_dependencies(root, rule, captures).unwrap():
            dependencies.add(Dependency(relation=relation.id, dependency=dependency))

    return Ok(QueryResult(dependencies=tuple(sorted(dependencies, key=lambda item: (item.relation, item.dependency)))))


# Keep the validated catalog and rules explicit, including the shared mixed-path normalization inputs.
@unwrap_to_error
def query_fileset_dependencies(  # noqa: CFQ002
    root: ProjectRootPath,
    catalog: FilesetCatalog,
    relations: tuple[RelationPair, ...],
    rules: tuple[Rule, ...],
    artifact: ArtifactId,
    *,
    relation_ids: set[RelationId] | None = None,
    cwd: PathInput | None = None,
) -> Result[QueryResult]:
    """Query a validated catalog and relation rules, returning existing dependencies.

    None selects every declared direction; an explicit set selects exactly those ids.
    """
    known_ids = {relation_id for relation in relations for relation_id in (relation.id, relation.reverse_id)}
    selected_ids = known_ids if relation_ids is None else relation_ids
    unknown_ids = selected_ids - known_ids
    if unknown_ids:
        return Err([errors.UnknownRelationFilter(relation=min(unknown_ids))])

    identity = normalize_path(str(artifact), root, cwd=cwd).unwrap()
    relations_by_id = {relation.id: relation for relation in relations}
    dependencies: set[Dependency] = set()

    for index, rule in enumerate(rules, start=1):
        relation = relations_by_id[rule.relation]
        with error_scope(f"rule {index} (`{rule.relation}`)", environment=True):
            for relation_id, reverse in ((relation.id, False), (relation.reverse_id, True)):
                if relation_id not in selected_ids:
                    continue
                filenames = evaluate_rule(root, catalog, rule, identity, reverse=reverse).unwrap()
                dependencies.update(
                    Dependency(relation=relation_id, dependency=ArtifactId(filename)) for filename in filenames
                )

    return Ok(QueryResult(dependencies=tuple(sorted(dependencies, key=lambda item: (item.relation, item.dependency)))))


@unwrap_to_error
def normalize_input_artifacts(
    root: ProjectRootPath,
    artifacts: list[ArtifactId],
    *,
    cwd: PathInput | None = None,
) -> Result[list[ArtifactId]]:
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
    relations_by_id: Mapping[RelationId, Relation],
    relation_filters: Sequence[str] | None,
) -> Result[set[RelationId]]:
    if not relation_filters:
        return Ok(set(relations_by_id))

    selected: set[RelationId] = set()

    for relation_filter in relation_filters:
        if relation_filter in relations_by_id:
            selected.add(relations_by_id[RelationId(relation_filter)].id)
            continue

        return Err([errors.UnknownRelationFilter(relation=relation_filter)])

    return Ok(selected)


@unwrap_to_error
def _evaluate_rule_dependencies(
    root: ProjectRootPath,
    rule: DependencyRule,
    captures: dict[str, str],
) -> Result[list[ArtifactId]]:
    dependencies: set[ArtifactId] = set()
    context = EvaluationContext(root=root, relation_id=rule.relation, captures=captures)

    dependencies.update(rule.output_source.evaluate(context).unwrap())

    return Ok(sorted(dependencies))
