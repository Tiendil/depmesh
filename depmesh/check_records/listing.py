"""Select or delete stored check records without discovering pairs or observing files."""

from collections.abc import Mapping, Sequence, Set

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh import storage
from depmesh.check_records.entities import ContextListing, FrontierAction, FrontierListing, ResolvedRecordSelection
from depmesh.check_records.errors import UnknownRecordSelector
from depmesh.check_records.frontier import frontier_ids
from depmesh.check_records.query import resolve_check_selections
from depmesh.checks import resolve_file_selections
from depmesh.checks.entities import (
    PENDING,
    CheckDefinitions,
    CheckMode,
    CheckName,
    CheckStatus,
    DirectorySelection,
    ModeName,
    RecordCount,
    RecordCounts,
    RecordDetails,
    RecordField,
    RecordFieldValue,
    RecordFileSelection,
    RecordFilters,
    RecordLimit,
    RecordQueryScope,
    RecordSelection,
)
from depmesh.domain.entities import RelationId
from depmesh.workspace import workspace


@unwrap_to_error
def _resolve_record_selection(
    *,
    selection: RecordSelection | None,
    check_names: Sequence[CheckName],
    relation_filters: Sequence[RelationId],
) -> Result[ResolvedRecordSelection]:
    """Keep all participants for summaries, even when their file selection matches nothing."""
    selections: Mapping[CheckName, RecordFileSelection]
    if isinstance(selection, ModeName):
        selections = resolve_check_selections(
            selection, check_names=check_names, relation_filters=relation_filters
        ).unwrap()
    else:
        project = workspace.get()
        checks = project.select_checks(check_names=check_names, relation_filters=relation_filters).unwrap()
        if selection is None:
            return Ok((checks.keys(), None))
        if isinstance(selection, CheckMode):
            if selection.files not in project.file_selectors:
                return Err([UnknownRecordSelector(selector=selection.files)])
            selections = resolve_file_selections(dict.fromkeys(checks, selection)).unwrap()
        else:
            selections = dict.fromkeys(checks, selection)

    candidates = [
        name
        for name, files in selections.items()
        if isinstance(files, DirectorySelection) or files.paths is None or files.paths
    ]
    return Ok((candidates, selections))


@unwrap_to_error
def summarize_records(
    *,
    selection: RecordSelection | None = None,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
    filters: RecordFilters = RecordFilters(),
) -> Result[RecordCounts]:
    """Count current matches in check declaration order, including checks with no matches."""
    checks, selections = _resolve_record_selection(
        selection=selection, check_names=check_names, relation_filters=relation_filters
    ).unwrap()
    counts: RecordCounts = {}
    if checks:
        counts = storage.current_record_counts(checks, filters=filters, selections=selections).unwrap()
    participating = checks if selections is None else selections.keys()
    return Ok({name: counts.get(name, {}) for name in participating})


@unwrap_to_error
def query_records(  # noqa: CFQ002 - Keep query options separate from shared record filters.
    *,
    selection: RecordSelection | None = None,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
    filters: RecordFilters = RecordFilters(),
    scope: RecordQueryScope = RecordQueryScope.current,
    fields: tuple[RecordField, ...] | None = None,
    order_by: tuple[RecordField, ...] | None = None,
    limit: RecordLimit | None = None,
) -> Result[list[RecordDetails]]:
    """Return ordered matches with reports when needed for ordering or the requested fields.

    Omitting fields requests full records. Otherwise only selected fields are guaranteed for output.
    """
    frontier = scope == RecordQueryScope.frontier
    records = _select_records(
        selection=selection,
        check_names=check_names,
        relation_filters=relation_filters,
        filters=filters,
        obsolete=scope == RecordQueryScope.obsolete,
        storage_limit=None if frontier or order_by else limit,
    ).unwrap()

    project = workspace.get()
    checks = project.checks
    if frontier:
        records = _restrict_to_frontier(records, checks).unwrap()

    order_by_report = order_by is not None and RecordField.report in order_by
    if order_by_report:
        records = _with_reports(records).unwrap()

    _order_records(records, checks)
    if order_by:
        contexts = project.check_record_contexts(record.check for record in records)

        def sort_key(record: RecordDetails) -> tuple[tuple[bool, RecordFieldValue], ...]:
            context = contexts[record.check]
            values = (record.field_value(field, context) for field in order_by)
            return tuple((value is None, value) for value in values)

        # A stable sort preserves the default processing order when all requested fields tie.
        records.sort(key=sort_key)

    if limit is not None:
        records = records[:limit]
    if not order_by_report and (fields is None or RecordField.report in fields):
        return _with_reports(records)
    return Ok(records)


@unwrap_to_error
def processing_frontier(
    *,
    selection: RecordSelection | None = None,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
    stop_on: Set[CheckStatus] = frozenset(),
) -> Result[FrontierListing]:
    """Return the ordered frontier of unfinished records and exact stop matches without running processors.

    A stop takes priority over processing for that record. Manual records still block their dependents.
    """
    records = _select_records(
        selection=selection,
        check_names=check_names,
        relation_filters=relation_filters,
        filters=RecordFilters(),
        storage_limit=None,
    ).unwrap()
    checks = workspace.get().checks
    unresolved = [
        record for record in records if record.status in stop_on or not checks[record.check].is_final(record.status)
    ]
    ready = _restrict_to_frontier(unresolved, checks).unwrap()
    _order_records(ready, checks)

    result: FrontierListing = []
    for record in _with_reports(ready).unwrap():
        if record.status in stop_on:
            action = FrontierAction.stop
        elif checks[record.check].processor_for(record.status) is not None:
            action = FrontierAction.process
        else:
            action = FrontierAction.manual
        result.append((record, action))
    return Ok(result)


@unwrap_to_error
def _restrict_to_frontier(records: list[RecordDetails], checks: CheckDefinitions) -> Result[list[RecordDetails]]:
    """Preserve input order and use all visible current pairs for paths between unresolved records."""
    if len(records) < 2:
        return Ok(records)

    pairs = storage.current_record_pairs(checks).unwrap()
    ready = frontier_ids(pairs, {record.record_id for record in records})
    return Ok([record for record in records if record.record_id in ready])


@unwrap_to_error
def _with_reports(records: list[RecordDetails]) -> Result[list[RecordDetails]]:
    """Load reports for records with results, preserving the input order."""
    ids_with_results = [record.record_id for record in records if record.status != PENDING]
    if not ids_with_results:
        return Ok(records)

    reports = storage.record_reports(ids_with_results).unwrap()
    return Ok(
        [
            record.model_copy(update={"report": reports[record.record_id]}) if record.record_id in reports else record
            for record in records
        ]
    )


@unwrap_to_error
def _select_records(
    *,
    selection: RecordSelection | None,
    check_names: Sequence[CheckName],
    relation_filters: Sequence[RelationId],
    filters: RecordFilters,
    storage_limit: RecordLimit | None,
    obsolete: bool = False,
) -> Result[list[RecordDetails]]:
    """Select matching records in storage order, limiting the read only when safe."""
    checks, selections = _resolve_record_selection(
        selection=selection, check_names=check_names, relation_filters=relation_filters
    ).unwrap()
    if not checks:
        return Ok([])

    # Limit an unrestricted pending query in storage because its order is already final.
    if filters.statuses != {PENDING} or (
        selections is not None
        and any(isinstance(files, DirectorySelection) or files.paths for files in selections.values())
    ):
        storage_limit = None
    return storage.record_details(
        checks, filters=filters, selections=selections, obsolete=obsolete, limit=storage_limit
    )


@unwrap_to_error
def delete_records(
    *,
    selection: RecordSelection | None = None,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
    filters: RecordFilters = RecordFilters(),
    obsolete: bool = False,
) -> Result[RecordCount]:
    """Remove exactly the visible matches, treating record IDs as ordinary filters."""
    checks, selections = _resolve_record_selection(
        selection=selection, check_names=check_names, relation_filters=relation_filters
    ).unwrap()
    if not checks:
        return Ok(RecordCount(0))
    return storage.delete_records(checks, filters=filters, selections=selections, obsolete=obsolete)


def delete_unconfigured_records() -> Result[RecordCount]:
    """Preserve every check in the active configuration, independent of modes and filters."""
    return storage.delete_records_except(workspace.get().checks.keys())


@unwrap_to_error
def list_contexts() -> Result[ContextListing]:
    """List nonempty contexts in exact name order, with the size of each deletion."""
    counts = storage.context_record_counts().unwrap()
    return Ok(sorted(counts.items()))


def delete_context() -> Result[RecordCount]:
    """Remove every stored version in the selected context, including checks absent from configuration."""
    return storage.delete_records_except(())


def _order_records(records: list[RecordDetails], checks: CheckDefinitions) -> None:
    """Preserve queue order for pending work and within each status rank."""
    if all(record.status == PENDING for record in records):
        return

    names = {record.check for record in records}
    ranks = {(name, status): rank for name in names for rank, status in enumerate(checks[name].statuses)}
    records.sort(key=lambda record: ranks.get((record.check, record.status), len(ranks)))
