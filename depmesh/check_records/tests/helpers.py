from typing import TypedDict

from llm_tool_cli.paths import ProjectPathId

from depmesh import storage
from depmesh.checks.entities import CheckName, RecordCutoff, RecordField, RecordIdentity, RecordLimit, RecordSelection
from depmesh.domain.entities import RelationId
from depmesh.storage.tests.helpers import StoredRecord, read_records


class _CheckSelection(TypedDict):
    selection: RecordSelection | None
    check_names: tuple[CheckName, ...]
    relation_filters: tuple[RelationId, ...]


class _QueryOutput(TypedDict):
    fields: tuple[RecordField, ...] | None
    order_by: tuple[RecordField, ...] | None
    limit: RecordLimit | None


ALL_CHECKS = _CheckSelection(selection=None, check_names=(), relation_filters=())
FULL_OUTPUT = _QueryOutput(fields=None, order_by=None, limit=None)


def queue(*pairs: tuple[str, str, str]) -> list[StoredRecord]:
    records = [
        RecordIdentity(
            check=CheckName(check),
            source=ProjectPathId(source),
            target=ProjectPathId(target),
            source_digest=None,
            target_digest=None,
        )
        for check, source, target in pairs
    ]
    storage.apply(deactivate=(), reactivate=(), enqueue=records, checks=(), cutoff=RecordCutoff(0)).unwrap()
    return read_records()
