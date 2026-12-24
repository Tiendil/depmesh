from llm_tool_cli.paths import ProjectPathId

from depmesh import storage
from depmesh.checks.entities import CheckName, RecordCutoff, RecordIdentity
from depmesh.storage.tests.helpers import StoredRecord, read_records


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
