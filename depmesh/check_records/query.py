from __future__ import annotations

from collections.abc import Mapping

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.check_records.entities import PairsByCheck, PairsBySelection, ScanObservations
from depmesh.checks.entities import CheckFileSelection, CheckName, RecordFileSelection
from depmesh.discovery.entities import Relation, RelationPair
from depmesh.discovery.query import discover_all_relation_pairs, discover_relation_pairs, matches_relation_pair
from depmesh.filesets import read_file_digests
from depmesh.filesets.errors import FileReadFailed
from depmesh.workspace import workspace


@unwrap_to_error
def discover_pairs_by_checks(
    selections: Mapping[CheckName, RecordFileSelection],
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
    selection: RecordFileSelection,
    *,
    known_pairs: frozenset[RelationPair],
    cache: PairsBySelection,
) -> Result[frozenset[RelationPair]]:
    """Keep the full graph for precedence. Explicit paths can add missing glob matches."""
    full = (relation.id, None)
    if full not in cache:
        cache[full] = discover_all_relation_pairs(relation).unwrap()
    pairs = cache[full]
    if isinstance(selection, CheckFileSelection) and selection.paths:
        key = (relation.id, selection.paths)
        if key not in cache:
            cache[key] = pairs | discover_relation_pairs(relation, selection.paths).unwrap()
        pairs = cache[key]

    if known_pairs <= pairs:
        return Ok(pairs)
    retained = {pair for pair in sorted(known_pairs - pairs) if matches_relation_pair(relation, pair).unwrap()}
    return Ok(pairs | retained)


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
