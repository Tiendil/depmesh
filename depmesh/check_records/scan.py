import time
from collections import Counter
from collections.abc import Collection, Mapping
from datetime import timedelta

from llm_tool_cli.core.result import Ok, Result, unwrap_to_error

from depmesh import storage
from depmesh.check_records.entities import FileCount, ResolvedRecordSelection, ScanObservations, ScanResult
from depmesh.check_records.query import discover_pairs_by_checks, observe_check_pairs
from depmesh.checks.entities import (
    PENDING,
    CheckFileSelection,
    CheckName,
    CheckStatus,
    RecordCutoff,
    RecordId,
    RecordIdentity,
)
from depmesh.storage.entities import StoredRecord
from depmesh.workspace import workspace


@unwrap_to_error
def scan(*, selection: ResolvedRecordSelection) -> Result[ScanResult]:
    """Refresh all pairs of participating checks, including checks with no files to process."""
    _, selections = selection
    if not selections:
        return Ok(
            ScanResult(
                statuses_by_check={},
                files_examined=FileCount(0),
                records_created=0,
                records_removed=0,
            )
        )

    project = workspace.get()
    remaining = project.checks.keys() - selections.keys()
    current = storage.current_records(selections.keys(), paths=None).unwrap()
    selected = {
        path
        for files in selections.values()
        if isinstance(files, CheckFileSelection) and files.paths
        for path in files.paths
    }
    if selected and remaining:
        current.update(storage.current_records(remaining, paths=selected).unwrap())

    known = {name: storage.known_pairs(name, paths=None).unwrap() for name in selections}
    pairs = discover_pairs_by_checks(selections, known_pairs=known).unwrap()

    # Examine both endpoints of disappearing pairs and only selected paths of other checks.
    referenced = frozenset(
        path
        for identity in current
        for path in (identity.source, identity.target)
        if identity.check in selections or path in selected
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
    return _reconcile(current, observations, checks=project.checks.keys(), cutoff=cutoff)


@unwrap_to_error
def _reconcile(
    current: Mapping[RecordIdentity, StoredRecord],
    observations: ScanObservations,
    *,
    checks: Collection[CheckName],
    cutoff: RecordCutoff,
) -> Result[ScanResult]:
    """Invalidate stale records across checks and match replacements only within the selection."""
    identities = observations.identities_by_check
    deactivate: list[RecordId] = []
    for identity, record in current.items():
        lost = identity.check in identities and identity not in identities[identity.check]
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
