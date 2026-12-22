from collections import Counter
from collections.abc import Mapping, Sequence, Set

from llm_tool_cli.core.result import Ok, Result, unwrap_to_error

from depmesh import storage
from depmesh.checks.entities import PENDING, CheckName, CheckStatus, ModeName, RecordId, RecordIdentity
from depmesh.domain.entities import RelationId
from depmesh.scanning.entities import FileCount, ScanObservations, ScanResult
from depmesh.scanning.query import discover_pairs_by_checks, observe_check_pairs, resolve_check_selections
from depmesh.storage.entities import StoredRecord
from depmesh.workspace import workspace


@unwrap_to_error
def scan(
    mode: ModeName,
    *,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
) -> Result[ScanResult]:
    """Resolve selectors before taking exclusive access to the records for this scan."""
    selections = resolve_check_selections(mode, check_names=check_names, relation_filters=relation_filters).unwrap()
    if not selections:
        return Ok(ScanResult(statuses_by_check={}, files_examined=FileCount(0), records_created=0, records_removed=0))

    current = storage.current_records(workspace.get().checks.keys()).unwrap()
    known = {name: storage.known_pairs(name).unwrap() for name in selections}
    pairs = discover_pairs_by_checks(selections, known_pairs=known).unwrap()

    # A current pair can disappear during discovery. Both of its endpoints still matter in scope.
    in_scope = {
        identity
        for identity in current
        if identity.check in selections
        and selections[identity.check].matches_pair(source=identity.source, target=identity.target)
    }
    selected = {path for selection in selections.values() if selection.paths for path in selection.paths}
    referenced = frozenset(
        path
        for identity in current
        for path in (identity.source, identity.target)
        if identity in in_scope or path in selected
    )
    observations = observe_check_pairs(pairs, referenced_paths=referenced).unwrap()
    return _reconcile(current, in_scope, observations)


@unwrap_to_error
def _reconcile(
    current: Mapping[RecordIdentity, StoredRecord],
    in_scope: Set[RecordIdentity],
    observations: ScanObservations,
) -> Result[ScanResult]:
    """Invalidate stale records across checks and match replacements only within the selection."""
    identities = observations.identities_by_check
    delete: list[RecordId] = []
    deactivate: list[RecordId] = []
    for identity, record in current.items():
        lost = identity in in_scope and identity not in identities[identity.check]
        if lost or observations.has_changed(identity):
            (delete if record.status == PENDING else deactivate).append(record.id)

    reactivate: list[RecordId] = []
    enqueue: list[RecordIdentity] = []
    counts: dict[CheckName, Counter[CheckStatus]] = {}
    for name, matches in identities.items():
        counts[name] = Counter()
        for identity in sorted(matches, key=lambda match: (match.source, match.target)):
            if identity in current:
                counts[name][current[identity].status] += 1
                continue
            retained = storage.find(identity).unwrap()
            if retained is None:
                enqueue.append(identity)
                counts[name][PENDING] += 1
            else:
                reactivate.append(retained.id)
                counts[name][retained.status] += 1

    result = ScanResult(
        statuses_by_check=counts,
        files_examined=observations.files_examined,
        records_created=len(enqueue),
        records_removed=len(delete),
    )
    if delete or deactivate or reactivate or enqueue:
        storage.apply(delete=delete, deactivate=deactivate, reactivate=reactivate, enqueue=enqueue).unwrap()
    return Ok(result)
