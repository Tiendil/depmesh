from __future__ import annotations

from collections.abc import Set

from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import PathInput, ProjectPathId, normalize_path

from depmesh.discovery import errors
from depmesh.discovery.entities import DependencyMatches, QueryResult, Relation, RelationPair, Rule
from depmesh.discovery.rules import evaluate_rule
from depmesh.domain.entities import ArtifactId, Dependency, RelationId
from depmesh.filesets import FilesetDiscovery, SelectionMatches, discover_selection


@unwrap_to_error
def _discover_rule_endpoints(
    discovery: FilesetDiscovery, relation_id: RelationId, rule: Rule
) -> Result[tuple[SelectionMatches, SelectionMatches]]:
    """Evaluate both endpoints independently in diagnostic order."""
    with error_scope(rule.diagnostic_label(relation_id), environment=True):
        with error_scope("source", environment=True):
            sources = discover_selection(discovery, rule.source).unwrap()
        with error_scope("target", environment=True):
            targets = discover_selection(discovery, rule.target).unwrap()
    return Ok((sources, targets))


@unwrap_to_error
def discover_all_relation_pairs(discovery: FilesetDiscovery, relation: Relation) -> Result[frozenset[RelationPair]]:
    """Join each rule's enumerated endpoints by their complete binding assignments."""
    pairs: set[RelationPair] = set()
    missing: set[ProjectPathId] = set()
    for rule in relation.rules:
        sources, targets = _discover_rule_endpoints(discovery, relation.id, rule).unwrap()
        missing.update(sources.missing_filenames)
        missing.update(targets.missing_filenames)

        targets_by_bindings = {part.bindings: part.files.filenames for part in targets.partitions}
        for part in sources.partitions:
            target_paths = targets_by_bindings.get(part.bindings)
            if target_paths is not None:
                pairs.update(RelationPair(source, target) for source in part.files for target in target_paths)

    # A missing path enumerated by one endpoint can match a glob in another rule
    # only as a supplied path. Its counterpart must still be discoverable there.
    if missing:
        pairs.update(discover_relation_pairs(discovery, relation, missing).unwrap())
    return Ok(frozenset(pairs))


@unwrap_to_error
def discover_relation_paths(discovery: FilesetDiscovery, relation: Relation) -> Result[frozenset[ProjectPathId]]:
    """Collect paths from every rule endpoint, including paths without a matching counterpart."""
    paths: set[ProjectPathId] = set()
    for rule in relation.rules:
        for matches in _discover_rule_endpoints(discovery, relation.id, rule).unwrap():
            for partition in matches.partitions:
                paths.update(partition.files.filenames)
    return Ok(frozenset(paths))


@unwrap_to_error
def discover_relation_pairs(
    discovery: FilesetDiscovery, relation: Relation, paths: Set[ProjectPathId]
) -> Result[frozenset[RelationPair]]:
    """Return the direct pairs of one relation found from either endpoint in the supplied paths.

    Only the original paths are queried. Each pair follows canonical rule order.
    When using paths from discover_relation_paths, reuse its discovery instance.
    """
    relation_ids = {relation.id, relation.reverse_id}
    pairs: set[RelationPair] = set()
    for path in sorted(paths):
        result = query_identity_dependencies(discovery, (relation,), path, relation_ids=relation_ids).unwrap()
        for dependency in result.dependencies:
            related = ProjectPathId(dependency.artifact)
            if dependency.relation == relation.id:
                pairs.add(RelationPair(source=path, target=related))
            else:
                pairs.add(RelationPair(source=related, target=path))
    return Ok(frozenset(pairs))


@unwrap_to_error
def matches_relation_pair(discovery: FilesetDiscovery, relation: Relation, pair: RelationPair) -> Result[bool]:
    """Match both supplied endpoints even when neither is enumerable by a glob."""
    matched = False
    for rule in relation.rules:
        with error_scope(rule.diagnostic_label(relation.id), environment=True):
            with error_scope("source", environment=True):
                source = discovery.matcher.match_selection(rule.source, pair.source).unwrap()
            with error_scope("target", environment=True):
                target = discovery.matcher.match_selection(rule.target, pair.target).unwrap()
            if source is not None and source == target:
                matched = True
    return Ok(matched)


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
    matches: DependencyMatches = {}
    collect_dependency_matches(discovery, relations, identity, relation_ids=relation_ids, matches=matches).unwrap()
    return resolve_dependency_matches(discovery, matches)


@unwrap_to_error
def collect_dependency_matches(
    discovery: FilesetDiscovery,
    relations: tuple[Relation, ...],
    identity: ProjectPathId,
    *,
    relation_ids: set[RelationId],
    matches: DependencyMatches,
) -> Result[None]:
    """Add the selected directions that reach each output path from this input."""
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
                        matches.setdefault(filename, set()).add(relation_id)
    return Ok(None)


@unwrap_to_error
def resolve_dependency_matches(discovery: FilesetDiscovery, matches: DependencyMatches) -> Result[QueryResult]:
    """Resolve output states in path order, reusing paths already checked during discovery."""
    dependencies: list[Dependency] = []
    for filename, matched_relation_ids in sorted(matches.items()):
        state = discovery.matcher.file_state(filename).unwrap()
        if state is not None:
            dependencies.extend(
                Dependency(relation=relation_id, artifact=ArtifactId(filename), state=state)
                for relation_id in matched_relation_ids
            )

    return Ok(QueryResult(dependencies=tuple(dependencies)))
