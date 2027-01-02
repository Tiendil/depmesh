import time
from collections import Counter
from collections.abc import Collection, Mapping
from datetime import timedelta

from llm_tool_cli.core.result import Ok, Result, unwrap_to_error

from depmesh import storage
from depmesh.discovery.entities import RelationPair
from depmesh.policies.entities import (
    PENDING,
    PolicyName,
    TaskCutoff,
    TaskId,
    TaskIdentity,
    TaskStatus,
)
from depmesh.storage.entities import StoredTask
from depmesh.tasks.entities import CurrentTaskMatches, FileCount, ResolvedTaskSelection, ScanObservations, ScanResult
from depmesh.tasks.query import discover_pairs_by_policies, observe_policy_pairs
from depmesh.workspace import workspace


@unwrap_to_error
def scan(*, selection: ResolvedTaskSelection) -> Result[ScanResult]:
    """Refresh all pairs of participating policies, including policies with no files to process."""
    _, selections = selection
    if not selections:
        return Ok(
            ScanResult(
                statuses_by_policy={},
                files_examined=FileCount(0),
                tasks_created=0,
                tasks_removed=0,
            )
        )

    project = workspace.get()
    remaining = project.policies.keys() - selections.keys()
    current = storage.current_tasks(selections.keys(), paths=None).unwrap()
    selected = {path for files in selections.values() if files.paths for path in files.paths}
    if selected and remaining:
        current.update(storage.current_tasks(remaining, paths=selected).unwrap())

    known = {name: storage.known_pairs(name, paths=None).unwrap() for name in selections}
    pairs = discover_pairs_by_policies(selections, known_pairs=known).unwrap()

    # Examine both endpoints of disappearing pairs and only selected paths of other policies.
    referenced = frozenset(
        path
        for identity in current
        for path in (identity.source, identity.target)
        if identity.policy in selections or path in selected
    )
    observations = observe_policy_pairs(pairs, referenced_paths=referenced).unwrap()

    # Only invalidate tasks touching observed counterparts. Do not follow
    # their other endpoints or extend the original selection.
    if remaining:
        digests = {path: digest for path, digest in observations.digests.items() if path not in selected}
        ineligible = observations.ineligible - selected
        if digests or ineligible:
            current.update(storage.differing_current_tasks(remaining, digests=digests, ineligible=ineligible).unwrap())
    retention_us = project.obsolete_pending_retention // timedelta(microseconds=1)
    cutoff = TaskCutoff(time.time_ns() // 1000 - retention_us)
    return _reconcile(current, observations, policies=project.policies.keys(), cutoff=cutoff)


def _match_current_tasks(
    current: Mapping[TaskIdentity, StoredTask],
    observations: ScanObservations,
) -> CurrentTaskMatches:
    """Count surviving tasks and leave only pairs that need a replacement or a first task."""
    # Policies can share the same immutable discovery result but reuse different tasks.
    unmatched = {name: set(pairs) for name, pairs in observations.pairs_by_policy.items()}
    counts = {name: Counter[TaskStatus]() for name in unmatched}
    deactivate: list[TaskId] = []
    for identity, task in current.items():
        # A changed endpoint invalidates its tasks even outside the participating policies.
        if observations.has_changed(identity):
            deactivate.append(task.id)
            continue
        if identity.policy not in unmatched:
            continue

        pairs = unmatched[identity.policy]
        pair = RelationPair(identity.source, identity.target)
        if pair not in pairs:
            deactivate.append(task.id)
            continue
        pairs.remove(pair)
        counts[identity.policy][task.status] += 1
    return CurrentTaskMatches(deactivate=deactivate, unmatched_pairs=unmatched, counts=counts)


@unwrap_to_error
def _reconcile(
    current: Mapping[TaskIdentity, StoredTask],
    observations: ScanObservations,
    *,
    policies: Collection[PolicyName],
    cutoff: TaskCutoff,
) -> Result[ScanResult]:
    """Invalidate stale tasks across policies and match replacements only within the selection."""
    matches = _match_current_tasks(current, observations)
    reactivate: list[TaskId] = []
    enqueue: list[TaskIdentity] = []
    for name, pairs in matches.unmatched_pairs.items():
        for pair in sorted(pairs):
            identity = observations.identity_for(name, pair)
            retained = storage.find(identity).unwrap()
            if retained is None:
                enqueue.append(identity)
                matches.counts[name][PENDING] += 1
            else:
                reactivate.append(retained.id)
                matches.counts[name][retained.status] += 1

    removed = storage.apply(
        deactivate=matches.deactivate, reactivate=reactivate, enqueue=enqueue, policies=policies, cutoff=cutoff
    ).unwrap()
    return Ok(
        ScanResult(
            statuses_by_policy=matches.counts,
            files_examined=observations.files_examined,
            tasks_created=len(enqueue),
            tasks_removed=removed,
        )
    )
