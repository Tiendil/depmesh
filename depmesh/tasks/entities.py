from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Set
from typing import NamedTuple, NewType

from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.paths import ProjectPathId

from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest, RelationId
from depmesh.policies.entities import (
    PENDING,
    PolicyDefinitions,
    PolicyFileSelection,
    PolicyName,
    ProcessingOptions,
    ProcessorDefinition,
    TaskCount,
    TaskDetails,
    TaskId,
    TaskIdentity,
    TaskStatus,
    TaskUpdate,
)
from depmesh.storage.entities import TaskOrderTime
from depmesh.tasks.frontier import PrecedenceGraph, order_tasks

type PairsByPolicy = dict[PolicyName, frozenset[RelationPair]]
type PairsBySelection = dict[tuple[RelationId, frozenset[ProjectPathId] | None], frozenset[RelationPair]]
# Candidate policies for storage reads and the full set of participating policies, including empty selections.
type ResolvedTaskSelection = tuple[Collection[PolicyName], Mapping[PolicyName, PolicyFileSelection]]
FileCount = NewType("FileCount", int)


class FrontierListing(BaseEntity):
    """Counts before precedence and the tasks ready to advance from the same selection."""

    selected: TaskCount
    unresolved: TaskCount
    ready: list[tuple[TaskDetails, ProcessorDefinition]]


class ProcessingState:
    """Track unresolved tasks and their cached data under the invocation's writer lock.

    Start with load_processing_state after any scan. Use processing_frontier to load
    reports and order tasks before dispatch. Pass the same state to apply_decisions
    so each committed batch is reflected in the next frontier.
    """

    __slots__ = ("_graph", "_order_times", "_policies", "_selected", "_unread_reports", "_unresolved")

    def __init__(
        self,
        *,
        selected: TaskCount,
        unresolved: dict[TaskId, tuple[TaskDetails, ProcessorDefinition]],
        graph: PrecedenceGraph,
        policies: PolicyDefinitions,
    ) -> None:
        """Take ownership of the selected unresolved tasks, initially loaded without reports."""
        self._selected = selected
        self._unresolved = unresolved
        self._graph = graph
        self._policies = policies
        self._order_times: dict[TaskId, TaskOrderTime] = {}
        self._unread_reports = {key for key, (task, _) in unresolved.items() if task.status != PENDING}

    def frontier_ids(self) -> set[TaskId]:
        """Keep all precedence paths while narrowing the matches to unresolved tasks."""
        return self._graph.frontier_ids(self._unresolved.keys())

    def tasks_with_unread_reports(self, ids: Set[TaskId]) -> list[TaskDetails]:
        """Return the tasks on this frontier whose stored reports still need loading."""
        return [self._unresolved[key][0] for key in self._unread_reports.intersection(ids)]

    def set_reports(self, tasks: Iterable[TaskDetails]) -> None:
        """Cache the requested tasks after a successful read, including those without a report."""
        for task in tasks:
            self._unresolved[task.task_id] = (task, self._unresolved[task.task_id][1])
            self._unread_reports.remove(task.task_id)

    def missing_order_times(self, ids: set[TaskId]) -> set[TaskId]:
        """A single ready task needs no timestamp to establish its position."""
        return ids.difference(self._order_times) if len(ids) > 1 else set()

    def set_order_times(self, times: Mapping[TaskId, TaskOrderTime]) -> None:
        self._order_times.update(times)

    def frontier_listing(self, ids: Set[TaskId]) -> FrontierListing:
        """Order the frontier after loading its outstanding reports and timestamps."""
        ready = [self._unresolved[key][0] for key in ids]
        if len(ready) > 1:
            # Restore storage order before applying the stable status ranking.
            ready.sort(key=lambda task: (self._order_times[task.task_id], task.task_id))
            order_tasks(ready, self._policies)
        # Reuse the workspace's validated processors without resolving their modules again.
        return FrontierListing.model_construct(
            selected=self._selected,
            unresolved=TaskCount(len(self._unresolved)),
            ready=[self._unresolved[task.task_id] for task in ready],
        )

    def apply_committed_changes(self, changes: Mapping[TaskId, TaskUpdate]) -> None:
        """Apply effective statuses and reports for changed tasks from a committed batch.

        Each dispatched task already had its report loaded when it reached the frontier.
        """
        for task_id, (status, report) in changes.items():
            task, _ = self._unresolved[task_id]
            processor = self._policies[task.policy].processor_for(status)
            self._order_times.pop(task_id, None)
            if processor is None:
                del self._unresolved[task_id]
            else:
                self._unresolved[task_id] = (task.model_copy(update={"status": status, "report": report}), processor)


class ActionRequestCompletion(BaseEntity):
    """The committed update and saved options for continuing processing."""

    tasks_changed: TaskCount
    options: ProcessingOptions


class ScanResult(BaseEntity):
    """Matched statuses and changes committed by one incremental scan."""

    statuses_by_policy: Mapping[PolicyName, Mapping[TaskStatus, int]]
    files_examined: FileCount
    tasks_created: int
    tasks_removed: int


class CurrentTaskMatches(NamedTuple):
    """Current task IDs to retire, pairs still to resolve and counts of unchanged tasks."""

    deactivate: list[TaskId]
    unmatched_pairs: dict[PolicyName, set[RelationPair]]
    counts: dict[PolicyName, Counter[TaskStatus]]


class ScanObservations(BaseEntity):
    """One observation per path, including paths needed only for invalidation."""

    pairs_by_policy: Mapping[PolicyName, frozenset[RelationPair]]
    digests: Mapping[ProjectPathId, FileDigest | None]
    ineligible: frozenset[ProjectPathId]

    @property
    def files_examined(self) -> FileCount:
        return FileCount(len(self.digests) + len(self.ineligible))

    def has_changed(self, identity: TaskIdentity) -> bool:
        """Only observed endpoints can invalidate a stored version."""
        return (
            identity.source in self.ineligible
            or identity.target in self.ineligible
            or self.digests.get(identity.source, identity.source_digest) != identity.source_digest
            or self.digests.get(identity.target, identity.target_digest) != identity.target_digest
        )

    def identity_for(self, policy: PolicyName, pair: RelationPair) -> TaskIdentity:
        """Build the identity of one discovered pair from the shared observations."""
        return TaskIdentity(
            policy=policy,
            source=pair.source,
            source_digest=self.digests[pair.source],
            target=pair.target,
            target_digest=self.digests[pair.target],
        )
