from collections.abc import Collection, Mapping
from typing import NewType

from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.paths import ProjectPathId

from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest, RelationId
from depmesh.policies.entities import (
    PolicyFileSelection,
    PolicyName,
    ProcessingOptions,
    ProcessorDefinition,
    TaskCount,
    TaskDetails,
    TaskIdentity,
    TaskStatus,
)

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

    @property
    def identities_by_policy(self) -> dict[PolicyName, frozenset[TaskIdentity]]:
        return {
            name: frozenset(
                TaskIdentity(
                    policy=name,
                    source=pair.source,
                    source_digest=self.digests[pair.source],
                    target=pair.target,
                    target_digest=self.digests[pair.target],
                )
                for pair in pairs
            )
            for name, pairs in self.pairs_by_policy.items()
        }
