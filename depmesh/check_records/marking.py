"""Record results for assessed versions or requeue current records."""

from collections.abc import Iterable, Mapping, Sequence

from llm_tool_cli.core.errors import EnvironmentErrors
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectConfigPath

from depmesh import storage
from depmesh.check_records.entities import ActionRequestCompletion
from depmesh.check_records.errors import (
    ActionRequestStatusNotAllowed,
    ActionRequestUnavailable,
    RecordNotCurrent,
    StaleRecord,
    StatusNotAllowed,
)
from depmesh.check_records.listing import query_records
from depmesh.checks.entities import (
    PENDING,
    ActionRequest,
    ActionRequestConfig,
    ActionRequestId,
    CheckName,
    CheckReport,
    CheckStatus,
    RecordCount,
    RecordDetails,
    RecordFilters,
    RecordId,
    RecordQueryScope,
    RecordSelection,
    RecordUpdate,
)
from depmesh.domain.entities import RelationId
from depmesh.filesets import read_file_digests
from depmesh.workspace import workspace


@unwrap_to_error
def mark_records(  # noqa: CFQ002 - Keep the handling of late results separate from shared record filters.
    status: CheckStatus,
    *,
    report: CheckReport | None,
    if_current: bool,
    selection: RecordSelection | None,
    check_names: Sequence[CheckName],
    relation_filters: Sequence[RelationId],
    filters: RecordFilters,
) -> Result[RecordCount]:
    """Apply one status to all matches. With if_current, skip IDs outside the current selection."""
    records = _resolve_mark_targets(
        status,
        if_current=if_current,
        selection=selection,
        check_names=check_names,
        relation_filters=relation_filters,
        filters=filters,
    ).unwrap()
    changes = _calculate_result_changes((record, (status, report)) for record in records)
    storage.update_results(changes).unwrap()
    return Ok(RecordCount(len(changes)))


@unwrap_to_error
def complete_action_request(
    action_request_id: ActionRequestId,
    status: CheckStatus,
    *,
    report: CheckReport | None,
    config_path: ProjectConfigPath,
) -> Result[ActionRequestCompletion]:
    """Apply one allowed transition under the same cache lock as the lookup."""
    request = storage.find_action_request(action_request_id).unwrap()
    if request is None or request.options.config_path != config_path:
        return Err([ActionRequestUnavailable(action_request_id=action_request_id)])

    with storage.record_context.scope(request.context):
        records = query_records(
            selection=None,
            check_names=(),
            relation_filters=(),
            filters=RecordFilters(record_ids=frozenset({request.record_id})),
            scope=RecordQueryScope.current,
            fields=None,
            order_by=None,
            limit=None,
        ).unwrap()
        if not records:
            return Err([ActionRequestUnavailable(action_request_id=action_request_id)])
        (record,) = records
        processor = workspace.get().checks[record.check].processor_for(record.status)
        if (
            not isinstance(processor, ActionRequestConfig)
            or ActionRequest.from_record(record, processor).digest != request.digest
        ):
            return Err([ActionRequestUnavailable(action_request_id=action_request_id)])
        if status not in processor.output:
            return Err([ActionRequestStatusNotAllowed(action_request_id=action_request_id, status=status)])

        changes = _calculate_result_changes([(record, (status, report))])
        storage.update_results(changes, completed_record=request.record_id).unwrap()
        return Ok(
            ActionRequestCompletion(
                records_changed=RecordCount(len(changes)), context=request.context, options=request.options
            )
        )


@unwrap_to_error
def apply_decisions(
    batch: Sequence[RecordDetails], decisions: Mapping[RecordId, RecordUpdate], *, verify_files: bool
) -> Result[None]:
    """Apply validated decisions for the current frontier batch under the invocation's cache lock."""
    stale: set[RecordId] = set()
    if verify_files:
        paths = {path for record in batch for path in (record.source, record.target)}
        digests = read_file_digests(paths).unwrap()
        differing = storage.differing_current_records(
            {record.check for record in batch}, digests=digests, ineligible=paths.difference(digests)
        ).unwrap()
        # Other records in the same check can share an endpoint with this batch.
        stale = {stored.id for stored in differing.values()}

    changes = _calculate_result_changes(
        (record, decisions[record.record_id]) for record in batch if record.record_id not in stale
    )
    storage.update_results(changes).unwrap()
    errors: EnvironmentErrors = [
        StaleRecord(record_id=record.record_id) for record in batch if record.record_id in stale
    ]
    return Err(errors) if errors else Ok(None)


@unwrap_to_error
def _resolve_mark_targets(
    status: CheckStatus,
    *,
    if_current: bool,
    selection: RecordSelection | None,
    check_names: Sequence[CheckName],
    relation_filters: Sequence[RelationId],
    filters: RecordFilters,
) -> Result[list[RecordDetails]]:
    """Resolve matching records and report ineligible IDs and disallowed statuses together."""
    records = query_records(
        selection=selection,
        check_names=check_names,
        relation_filters=relation_filters,
        filters=filters,
        scope=RecordQueryScope.current,
        fields=None,
        order_by=None,
        limit=None,
    ).unwrap()
    checks = workspace.get().checks

    missing: frozenset[RecordId] = frozenset()
    if not if_current:
        # A current record may have been excluded by another filter, such as --status pending on a retry.
        missing = filters.record_ids.difference(record.record_id for record in records)
    if missing and checks:
        visible = storage.record_details(
            checks, filters=RecordFilters(record_ids=missing), selections=None, obsolete=False, limit=None
        ).unwrap()
        missing = missing.difference(record.record_id for record in visible)

    if missing and checks and status != PENDING:
        # Validate IDs independently of the caller's other filters, just as for current records.
        pending = RecordFilters(record_ids=missing, statuses=frozenset({PENDING}))
        retained = storage.record_details(checks, filters=pending, obsolete=True, selections=None, limit=None).unwrap()
        late_ids = frozenset(record.record_id for record in retained)
        missing = missing.difference(late_ids)
        if late_ids:
            late_records = query_records(
                selection=selection,
                check_names=check_names,
                relation_filters=relation_filters,
                filters=filters.model_copy(update={"record_ids": late_ids}),
                scope=RecordQueryScope.obsolete,
                fields=None,
                order_by=None,
                limit=None,
            ).unwrap()
            records.extend(late_records)

    errors: EnvironmentErrors = [RecordNotCurrent(record_id=record_id) for record_id in sorted(missing)]
    for name in dict.fromkeys(record.check for record in records):
        if status not in checks[name].statuses:
            errors.append(StatusNotAllowed(check=name, status=status))
    if errors:
        return Err(errors)
    return Ok(records)


def _calculate_result_changes(updates: Iterable[tuple[RecordDetails, RecordUpdate]]) -> dict[RecordId, RecordUpdate]:
    """Preserve omitted reports except when requeueing, and skip unchanged results."""
    changes: dict[RecordId, RecordUpdate] = {}
    for record, (status, report) in updates:
        if status == PENDING:
            result_report = None
        else:
            result_report = record.report if report is None else report
        if status != record.status or result_report != record.report:
            changes[record.record_id] = (status, result_report)
    return changes
