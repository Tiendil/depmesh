from __future__ import annotations

from collections.abc import Mapping, Sequence

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh.checks import resolve_file_selections
from depmesh.checks.entities import CheckFileSelection, CheckName, ModeName, RecordIdentity
from depmesh.discovery.entities import Relation, RelationPair
from depmesh.discovery.query import discover_relation_pairs, discover_relation_paths
from depmesh.domain.entities import RelationId
from depmesh.filesets import FilesetDiscovery, read_file_digests
from depmesh.filesets.errors import FileReadFailed
from depmesh.scanning.entities import FileCount, PairsByCheck, ScanResult
from depmesh.workspace import workspace


@unwrap_to_error
def scan(
    mode: ModeName,
    *,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
) -> Result[ScanResult]:
    """Observe the selected checks in the active workspace without running them or storing records."""
    selections = resolve_check_selections(mode, check_names=check_names, relation_filters=relation_filters).unwrap()
    pairs = discover_pairs_by_checks(selections).unwrap()
    return observe_check_pairs(pairs)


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


@unwrap_to_error
def observe_check_pairs(pairs_by_check: PairsByCheck) -> Result[ScanResult]:
    """Return record identities and the number of distinct endpoint paths examined across checks."""
    paths = {path for pairs in pairs_by_check.values() for pair in pairs for path in pair}
    digests = read_file_digests(paths).unwrap()
    if ineligible := paths - digests.keys():
        return Err([FileReadFailed(path=min(ineligible), reason="path became a directory or other nonregular entry")])

    observed: dict[CheckName, frozenset[RecordIdentity]] = {}
    for name, pairs in pairs_by_check.items():
        observed[name] = frozenset(
            RecordIdentity(
                check=name,
                source=pair.source,
                source_digest=digests[pair.source],
                target=pair.target,
                target_digest=digests[pair.target],
            )
            for pair in pairs
        )
    return Ok(ScanResult(identities_by_check=observed, files_examined=FileCount(len(digests))))
