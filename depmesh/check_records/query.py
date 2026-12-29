from __future__ import annotations

from collections.abc import Mapping, Sequence

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.check_records.entities import PairsByCheck, PairsBySelection, ScanObservations
from depmesh.checks.entities import CheckFileSelection, CheckMode, CheckName, ModeName
from depmesh.discovery.entities import Relation, RelationPair
from depmesh.discovery.query import discover_all_relation_pairs, discover_relation_pairs, matches_relation_pair
from depmesh.domain.entities import RelationId
from depmesh.filesets import fileset_cache, read_file_digests
from depmesh.filesets.errors import FileReadFailed
from depmesh.workspace import workspace


@unwrap_to_error
def resolve_file_selections(modes: Mapping[CheckName, CheckMode]) -> Result[dict[CheckName, CheckFileSelection]]:
    """Discover each requested fileset once, preserving each check's own policy."""
    selections = {}
    for name, mode in modes.items():
        paths = None if mode.files is None else fileset_cache.get().discover_fileset_matches(mode.files).unwrap().paths
        # Preserve the shared immutable set of validated paths.
        selections[name] = CheckFileSelection.model_construct(paths=paths, policy=mode.policy)
    return Ok(selections)


@unwrap_to_error
def resolve_check_selections(
    mode: ModeName,
    *,
    check_names: Sequence[CheckName],
    relation_filters: Sequence[RelationId],
) -> Result[dict[CheckName, CheckFileSelection]]:
    """Resolve file selections for the requested mode and filters without discovering pairs."""
    modes = (
        workspace.get().select_check_modes(mode, check_names=check_names, relation_filters=relation_filters).unwrap()
    )
    return resolve_file_selections(modes)


@unwrap_to_error
def discover_pairs_by_checks(
    selections: Mapping[CheckName, CheckFileSelection],
    *,
    known_pairs: PairsByCheck,
) -> Result[PairsByCheck]:
    """Discover pairs in selection order for checks from the active workspace."""
    compiled_workspace = workspace.get()

    cache: PairsBySelection = {}
    pairs_by_check: PairsByCheck = {}
    for name, selection in selections.items():
        relation = compiled_workspace.get_relation(compiled_workspace.checks[name].relation)
        known = known_pairs.get(name, frozenset())
        pairs_by_check[name] = discover_pairs_by_check(relation, selection, known_pairs=known, cache=cache).unwrap()
    return Ok(pairs_by_check)


@unwrap_to_error
def discover_pairs_by_check(
    relation: Relation,
    selection: CheckFileSelection,
    *,
    known_pairs: frozenset[RelationPair],
    cache: PairsBySelection,
) -> Result[frozenset[RelationPair]]:
    """Share raw pairs only within one discovery, before applying this check's policy and history."""
    paths = selection.paths
    key = (relation.id, paths)
    if key not in cache:
        if paths is None:
            cache[key] = discover_all_relation_pairs(relation).unwrap()
        else:
            cache[key] = discover_relation_pairs(relation, paths).unwrap()

    pairs = cache[key]
    if paths is None and known_pairs <= pairs:
        return Ok(pairs)

    selected = {pair for pair in pairs if selection.matches_pair(source=pair.source, target=pair.target)}
    for pair in sorted(known_pairs):
        # Both endpoints have already been checked against every rule.
        if pair in pairs and (paths is None or (pair.source in paths and pair.target in paths)):
            continue
        if (
            selection.matches_pair(source=pair.source, target=pair.target)
            and matches_relation_pair(relation, pair).unwrap()
        ):
            selected.add(pair)
    return Ok(frozenset(selected))


@unwrap_to_error
def observe_check_pairs(
    pairs_by_check: PairsByCheck, *, referenced_paths: frozenset[ProjectPathId]
) -> Result[ScanObservations]:
    """Observe both endpoints and any additional paths once across all checks."""
    paths = {path for pairs in pairs_by_check.values() for pair in pairs for path in pair}
    digests = read_file_digests(paths | referenced_paths).unwrap()
    if ineligible := paths - digests.keys():
        return Err([FileReadFailed(path=min(ineligible), reason="path became a directory or other nonregular entry")])

    return Ok(
        ScanObservations(
            pairs_by_check=pairs_by_check, digests=digests, ineligible=frozenset(referenced_paths.difference(digests))
        )
    )
