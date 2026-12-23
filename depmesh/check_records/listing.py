"""Select or delete stored check records without discovering pairs or observing files."""

from collections.abc import Mapping, Sequence

from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh import storage
from depmesh.check_records.entities import ResolvedRecordSelection
from depmesh.check_records.errors import UnknownRecordSelector
from depmesh.check_records.frontier import frontier_ids
from depmesh.check_records.query import resolve_check_selections
from depmesh.checks import resolve_file_selections
from depmesh.checks.entities import (
    PENDING,
    CheckDefinitions,
    CheckMode,
    CheckName,
    DirectorySelection,
    ModeName,
    RecordCount,
    RecordCounts,
    RecordDetails,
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
def query_records(
    *,
    selection: RecordSelection | None = None,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
    filters: RecordFilters = RecordFilters(),
    scope: RecordQueryScope = RecordQueryScope.current,
    limit: RecordLimit | None = None,
) -> Result[list[RecordDetails]]:
    """Return visible records in processing order, applying any limit last."""
    frontier = scope == RecordQueryScope.frontier
    records = _select_records(
        selection=selection,
        check_names=check_names,
        relation_filters=relation_filters,
        filters=filters,
        obsolete=scope == RecordQueryScope.obsolete,
        storage_limit=None if frontier else limit,
    ).unwrap()

    checks = workspace.get().checks
    if frontier and len(records) > 1:
        # A nonmatching record can still connect two matches, even across checks.
        pairs = storage.current_record_pairs(checks).unwrap()
        ready = frontier_ids(pairs, {record.record_id for record in records})
        records = [record for record in records if record.record_id in ready]

    _order_records(records, checks)
    return Ok(records if limit is None else records[:limit])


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


def _order_records(records: list[RecordDetails], checks: CheckDefinitions) -> None:
    """Preserve queue order for pending work and within each status rank."""
    if all(record.status == PENDING for record in records):
        return

    names = {record.check for record in records}
    ranks = {(name, status): rank for name in names for rank, status in enumerate(checks[name].statuses)}
    records.sort(key=lambda record: ranks.get((record.check, record.status), len(ranks)))
