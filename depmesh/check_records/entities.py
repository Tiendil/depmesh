from collections.abc import Collection, Mapping
from typing import NewType

from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.paths import ProjectPathId

from depmesh.checks.entities import (
    CheckContext,
    CheckName,
    CheckStatus,
    ProcessingOptions,
    ProcessorDefinition,
    RecordCount,
    RecordDetails,
    RecordFileSelection,
    RecordIdentity,
)
from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest, RelationId

type ContextListing = list[tuple[CheckContext, RecordCount]]
type PairsByCheck = dict[CheckName, frozenset[RelationPair]]
type PairsBySelection = dict[tuple[RelationId, frozenset[ProjectPathId] | None], frozenset[RelationPair]]
# Candidate checks for storage reads and the full set of participating checks, including empty selections.
type ResolvedRecordSelection = tuple[Collection[CheckName], Mapping[CheckName, RecordFileSelection]]
FileCount = NewType("FileCount", int)


type FrontierListing = list[tuple[RecordDetails, ProcessorDefinition]]


class ActionRequestCompletion(BaseEntity):
    """The committed update and inputs for continuing in the original context."""

    records_changed: RecordCount
    context: CheckContext
    options: ProcessingOptions


class ScanResult(BaseEntity):
    """Matched statuses and changes committed by one incremental scan."""

    statuses_by_check: Mapping[CheckName, Mapping[CheckStatus, int]]
    files_examined: FileCount
    records_created: int
    records_removed: int


class ScanObservations(BaseEntity):
    """One observation per path, including paths needed only for invalidation."""

    pairs_by_check: Mapping[CheckName, frozenset[RelationPair]]
    digests: Mapping[ProjectPathId, FileDigest | None]
    ineligible: frozenset[ProjectPathId]

    @property
    def files_examined(self) -> FileCount:
        return FileCount(len(self.digests) + len(self.ineligible))

    def has_changed(self, identity: RecordIdentity) -> bool:
        """Only observed endpoints can invalidate a stored version."""
        return (
            identity.source in self.ineligible
            or identity.target in self.ineligible
            or self.digests.get(identity.source, identity.source_digest) != identity.source_digest
            or self.digests.get(identity.target, identity.target_digest) != identity.target_digest
        )

    @property
    def identities_by_check(self) -> dict[CheckName, frozenset[RecordIdentity]]:
        return {
            name: frozenset(
                RecordIdentity(
                    check=name,
                    source=pair.source,
                    source_digest=self.digests[pair.source],
                    target=pair.target,
                    target_digest=self.digests[pair.target],
                )
                for pair in pairs
            )
            for name, pairs in self.pairs_by_check.items()
        }
