from typing import NamedTuple

from llm_tool_cli.core.entities import BaseEntity

from depmesh.checks.entities import (
    ActionRequestDigest,
    CheckContext,
    CheckName,
    CheckStatus,
    ProcessingOptions,
    RecordId,
)
from depmesh.discovery.entities import RelationPair

type CurrentRecordPairs = dict[CheckName, dict[RecordId, RelationPair]]


class Catalog(NamedTuple):
    """Both directions of the invocation's word and ID mapping."""

    ids: dict[str, int]
    words: dict[int, str]


class StoredActionRequest(BaseEntity):
    """The offered decision and processing inputs for a current record."""

    context: CheckContext
    record_id: RecordId
    digest: ActionRequestDigest
    options: ProcessingOptions


class StoredRecord(BaseEntity):
    """The database ID and status belonging to a stored record identity."""

    id: RecordId
    status: CheckStatus
