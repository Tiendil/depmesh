from __future__ import annotations

from collections.abc import Mapping, Sequence

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.checks import resolve_file_selections
from depmesh.checks.entities import CheckFileSelection, CheckName, ModeName
from depmesh.discovery.entities import Relation, RelationPair
from depmesh.discovery.query import discover_all_relation_pairs, discover_relation_pairs, matches_relation_pair
from depmesh.domain.entities import RelationId
from depmesh.filesets import FilesetDiscovery, read_file_digests
from depmesh.filesets.errors import FileReadFailed
from depmesh.scanning.entities import PairsByCheck, PairsBySelection, ScanObservations
from depmesh.workspace import workspace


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
    *,
    known_pairs: PairsByCheck | None = None,
) -> Result[PairsByCheck]:
    """Discover pairs in selection order for checks from the active workspace."""
    compiled_workspace = workspace.get()
    relations_by_id = {
        relation_id: relation
        for relation in compiled_workspace.relations
        for relation_id in (relation.id, relation.reverse_id)
    }

    discovery = FilesetDiscovery()
    cache: PairsBySelection = {}
    pairs_by_check: PairsByCheck = {}
    for name, selection in selections.items():
        relation = relations_by_id[compiled_workspace.checks[name].relation]
        known = known_pairs.get(name, frozenset()) if known_pairs else frozenset()
        pairs_by_check[name] = discover_pairs_by_check(
            discovery, relation, selection, known_pairs=known, cache=cache
        ).unwrap()
    return Ok(pairs_by_check)


@unwrap_to_error
def discover_pairs_by_check(
    discovery: FilesetDiscovery,
    relation: Relation,
    selection: CheckFileSelection,
    *,
    known_pairs: frozenset[RelationPair] = frozenset(),
    cache: PairsBySelection | None = None,
) -> Result[frozenset[RelationPair]]:
    """Share raw pairs only within one discovery, before applying this check's policy and history."""
    paths = selection.paths
    if cache is None:
        cache = {}
    key = (relation.id, paths)
    if key not in cache:
        if paths is None:
            cache[key] = discover_all_relation_pairs(discovery, relation).unwrap()
        else:
            cache[key] = discover_relation_pairs(discovery, relation, paths).unwrap()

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
            and matches_relation_pair(discovery, relation, pair).unwrap()
        ):
            selected.add(pair)
    return Ok(frozenset(selected))


@unwrap_to_error
def observe_check_pairs(
    pairs_by_check: PairsByCheck, *, referenced_paths: frozenset[ProjectPathId] = frozenset()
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
