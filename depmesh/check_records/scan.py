import time
from collections import Counter
from collections.abc import Collection, Mapping, Sequence, Set
from datetime import timedelta

from llm_tool_cli.core.result import Ok, Result, unwrap_to_error

from depmesh import storage
from depmesh.check_records.entities import FileCount, ScanObservations, ScanResult
from depmesh.check_records.query import discover_pairs_by_checks, observe_check_pairs, resolve_check_selections
from depmesh.checks.entities import PENDING, CheckName, CheckStatus, ModeName, RecordCutoff, RecordId, RecordIdentity
from depmesh.domain.entities import RelationId
from depmesh.storage.entities import StoredRecord
from depmesh.workspace import workspace


@unwrap_to_error
def scan(
    mode: ModeName,
    *,
    check_names: Sequence[CheckName],
    relation_filters: Sequence[RelationId],
) -> Result[ScanResult]:
    """Resolve filesets before taking exclusive access to the records for this scan."""
    selections = resolve_check_selections(mode, check_names=check_names, relation_filters=relation_filters).unwrap()
    unrestricted = {name for name, selection in selections.items() if selection.paths is None}
    selected = {path for selection in selections.values() if selection.paths for path in selection.paths}
    if not unrestricted and not selected:
        return Ok(
            ScanResult(
                statuses_by_check={name: {} for name in selections},
                files_examined=FileCount(0),
                records_created=0,
                records_removed=0,
            )
        )

    # Every current pair in scope either belongs to an unrestricted check or
    # touches a selected path. Selected paths can also invalidate filtered checks.
    project = workspace.get()
    remaining = project.checks.keys() - unrestricted
    current = storage.current_records(unrestricted, paths=None).unwrap() if unrestricted else {}
    if selected and remaining:
        current.update(storage.current_records(remaining, paths=selected).unwrap())

    known = {name: storage.known_pairs(name, paths=selection.paths).unwrap() for name, selection in selections.items()}
    pairs = discover_pairs_by_checks(selections, known_pairs=known).unwrap()

    # A current pair can disappear during discovery. Both of its endpoints still matter in scope.
    in_scope = {
        identity
        for identity in current
        if identity.check in selections
        and selections[identity.check].matches_pair(source=identity.source, target=identity.target)
    }
    referenced = frozenset(
        path
        for identity in current
        for path in (identity.source, identity.target)
        if identity in in_scope or path in selected
    )
    observations = observe_check_pairs(pairs, referenced_paths=referenced).unwrap()

    # Only invalidate records touching observed counterparts. Do not follow
    # their other endpoints or extend the original selection.
    if remaining:
        digests = {path: digest for path, digest in observations.digests.items() if path not in selected}
        ineligible = observations.ineligible - selected
        if digests or ineligible:
            current.update(
                storage.differing_current_records(remaining, digests=digests, ineligible=ineligible).unwrap()
            )
    retention_us = project.obsolete_pending_retention // timedelta(microseconds=1)
    cutoff = RecordCutoff(time.time_ns() // 1000 - retention_us)
    return _reconcile(current, in_scope, observations, checks=project.checks.keys(), cutoff=cutoff)


@unwrap_to_error
def _reconcile(
    current: Mapping[RecordIdentity, StoredRecord],
    in_scope: Set[RecordIdentity],
    observations: ScanObservations,
    *,
    checks: Collection[CheckName],
    cutoff: RecordCutoff,
) -> Result[ScanResult]:
    """Invalidate stale records across checks and match replacements only within the selection."""
    identities = observations.identities_by_check
    deactivate: list[RecordId] = []
    for identity, record in current.items():
        lost = identity in in_scope and identity not in identities[identity.check]
        if lost or observations.has_changed(identity):
            deactivate.append(record.id)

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

    removed = storage.apply(
        deactivate=deactivate, reactivate=reactivate, enqueue=enqueue, checks=checks, cutoff=cutoff
    ).unwrap()
    return Ok(
        ScanResult(
            statuses_by_check=counts,
            files_examined=observations.files_examined,
            records_created=len(enqueue),
            records_removed=removed,
        )
    )
