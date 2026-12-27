from llm_tool_cli.paths import ProjectPathId

from depmesh.checks.entities import CheckName, CheckReport, CheckStatus, RecordDetails, RecordId
from depmesh.domain.entities import FileState


def review_batch() -> tuple[RecordDetails, RecordDetails]:
    first = RecordDetails(
        record_id=RecordId(7),
        check=CheckName("review"),
        source=ProjectPathId("@/src/é.py"),
        source_state=FileState.missing,
        target=ProjectPathId("@/README.md"),
        target_state=FileState.present,
        status=CheckStatus("review"),
        report=CheckReport("Check.\n"),
    )
    second = first.replace(record_id=RecordId(3), source=ProjectPathId("@/src/module.py"), report=None)
    return first, second
