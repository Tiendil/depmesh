"""Record or withdraw results for the current versions matched by a scan."""

from collections.abc import Sequence

from llm_tool_cli.core.errors import EnvironmentErrors
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh import storage
from depmesh.check_records.errors import RecordNotCurrent, StatusNotAllowed
from depmesh.check_records.listing import query_records
from depmesh.checks.entities import (
    PENDING,
    CheckName,
    CheckReport,
    CheckStatus,
    RecordCount,
    RecordFilters,
    RecordId,
    RecordSelection,
)
from depmesh.domain.entities import RelationId
from depmesh.workspace import workspace


@unwrap_to_error
def mark_records(
    status: CheckStatus,
    *,
    report: CheckReport | None = None,
    selection: RecordSelection | None = None,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
    filters: RecordFilters = RecordFilters(),
) -> Result[RecordCount]:
    """Apply one status to all matches. Only completed assessments take a report."""
    records = query_records(
        selection=selection, check_names=check_names, relation_filters=relation_filters, filters=filters
    ).unwrap()
    checks = workspace.get().checks

    # A current record may have been excluded by another filter, such as --status pending on a retry.
    missing = filters.record_ids.difference(record.record_id for record in records)
    if missing and checks:
        visible = storage.record_details(checks, filters=RecordFilters(record_ids=missing)).unwrap()
        missing = missing.difference(record.record_id for record in visible)
    errors: EnvironmentErrors = [RecordNotCurrent(record_id=record_id) for record_id in sorted(missing)]
    for name in dict.fromkeys(record.check for record in records):
        if status not in checks[name].statuses:
            errors.append(StatusNotAllowed(check=name, status=status))
    if errors:
        return Err(errors)

    changes: dict[RecordId, CheckReport | None] = {}
    for record in records:
        result_report = record.report if report is None else report
        if status == PENDING:
            result_report = None
        if status != record.status or result_report != record.report:
            changes[record.record_id] = result_report
    storage.update_results(status, changes).unwrap()
    return Ok(RecordCount(len(changes)))
