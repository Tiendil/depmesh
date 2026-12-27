from depmesh.checks.entities import CheckName, ProcessorKind, ProcessorName, RecordId
from depmesh.processing.errors import UnsupportedProcessor


class TestUnsupportedProcessor:
    def test_as_record__identifies_the_selected_processor_and_record(self) -> None:
        error = UnsupportedProcessor(
            check=CheckName("audit"),
            processor=ProcessorName("review"),
            processor_kind=ProcessorKind.codex,
            record_id=RecordId(17),
        )

        record = error.as_record()
        assert record["code"] == "unsupported_processor"
        assert record["check"] == "audit"
        assert record["processor"] == "review"
        assert record["processor_kind"] == "codex"
        assert record["record_id"] == 17
        assert all(value in error.format_message() for value in ("audit", "review", "codex", "17"))
        assert error.ways_to_fix
