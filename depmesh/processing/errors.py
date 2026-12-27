from depmesh.checks.entities import CheckName, ProcessorKind, ProcessorName, RecordId
from depmesh.core import errors as core_errors


class EnvironmentError(core_errors.EnvironmentError):
    code: str = "processing_error"


class UnsupportedProcessor(EnvironmentError):
    code: str = "unsupported_processor"
    message: str = (
        "Check `{error.check}` selected processor `{error.processor}` for record {error.record_id}. "
        "Depmesh cannot run processors of kind `{error.processor_kind}`."
    )
    ways_to_fix: list[str] = [
        "Only `constant` processors can run. Inspect the record with "
        "`depmesh checks query --context CONTEXT --record {error.record_id}` and use `checks mark` after assessment."
    ]
    check: CheckName
    processor: ProcessorName
    processor_kind: ProcessorKind
    record_id: RecordId
