from __future__ import annotations

from collections.abc import Mapping

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.discovery.entities import Relation, RelationPair
from depmesh.discovery.query import discover_all_relation_pairs, discover_relation_pairs, matches_relation_pair
from depmesh.filesets import read_file_digests
from depmesh.filesets.errors import FileReadFailed
from depmesh.policies.entities import PolicyFileSelection, PolicyName, TaskFileSelection
from depmesh.tasks.entities import PairsByPolicy, PairsBySelection, ScanObservations
from depmesh.workspace import workspace


@unwrap_to_error
def discover_pairs_by_policies(
    selections: Mapping[PolicyName, TaskFileSelection],
    *,
    known_pairs: PairsByPolicy,
) -> Result[PairsByPolicy]:
    """Discover pairs in selection order for policies from the active workspace."""
    compiled_workspace = workspace.get()

    cache: PairsBySelection = {}
    pairs_by_policy: PairsByPolicy = {}
    for name, selection in selections.items():
        relation = compiled_workspace.get_relation(compiled_workspace.policies[name].relation)
        known = known_pairs.get(name, frozenset())
        pairs_by_policy[name] = discover_pairs_by_policy(relation, selection, known_pairs=known, cache=cache).unwrap()
    return Ok(pairs_by_policy)


@unwrap_to_error
def discover_pairs_by_policy(
    relation: Relation,
    selection: TaskFileSelection,
    *,
    known_pairs: frozenset[RelationPair],
    cache: PairsBySelection,
) -> Result[frozenset[RelationPair]]:
    """Keep the full graph for precedence. Explicit paths can add missing glob matches."""
    full = (relation.id, None)
    if full not in cache:
        cache[full] = discover_all_relation_pairs(relation).unwrap()
    pairs = cache[full]
    if isinstance(selection, PolicyFileSelection) and selection.paths:
        key = (relation.id, selection.paths)
        if key not in cache:
            cache[key] = pairs | discover_relation_pairs(relation, selection.paths).unwrap()
        pairs = cache[key]

    if known_pairs <= pairs:
        return Ok(pairs)
    retained = {pair for pair in sorted(known_pairs - pairs) if matches_relation_pair(relation, pair).unwrap()}
    return Ok(pairs | retained)


@unwrap_to_error
def observe_policy_pairs(
    pairs_by_policy: PairsByPolicy, *, referenced_paths: frozenset[ProjectPathId]
) -> Result[ScanObservations]:
    """Observe both endpoints and any additional paths once across all policies."""
    paths = {path for pairs in pairs_by_policy.values() for pair in pairs for path in pair}
    digests = read_file_digests(paths | referenced_paths).unwrap()
    if ineligible := paths - digests.keys():
        return Err([FileReadFailed(path=min(ineligible), reason="path became a directory or other nonregular entry")])

    return Ok(
        ScanObservations(
            pairs_by_policy=pairs_by_policy,
            digests=digests,
            ineligible=frozenset(referenced_paths.difference(digests)),
        )
    )
