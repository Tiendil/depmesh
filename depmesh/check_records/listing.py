"""Select or delete stored check records without discovering pairs or observing files."""

from collections.abc import Sequence

from llm_tool_cli.core.result import Ok, Result, unwrap_to_error

from depmesh import storage
from depmesh.check_records.entities import ResolvedRecordSelection
from depmesh.check_records.frontier import frontier_ids
from depmesh.check_records.query import resolve_check_selections
from depmesh.checks.entities import (
    PENDING,
    CheckDefinitions,
    CheckName,
    ModeName,
    RecordCount,
    RecordCounts,
    RecordDetails,
    RecordFilters,
    RecordLimit,
    RecordQueryScope,
)
from depmesh.domain.entities import RelationId
from depmesh.workspace import workspace


@unwrap_to_error
def _resolve_record_selection(
    *,
    mode: ModeName | None,
    check_names: Sequence[CheckName],
    relation_filters: Sequence[RelationId],
) -> Result[ResolvedRecordSelection]:
    """Return checks that can match and keep every participating mode selection for summaries."""
    if mode is None:
        checks = workspace.get().select_checks(check_names=check_names, relation_filters=relation_filters).unwrap()
        return Ok((checks.keys(), None))

    selections = resolve_check_selections(mode, check_names=check_names, relation_filters=relation_filters).unwrap()
    candidates = [name for name, selection in selections.items() if selection.paths is None or selection.paths]
    return Ok((candidates, selections))


@unwrap_to_error
def summarize_records(
    *,
    mode: ModeName | None = None,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
    filters: RecordFilters = RecordFilters(),
) -> Result[RecordCounts]:
    """Count current matches in check declaration order, including checks with no matches."""
    checks, selections = _resolve_record_selection(
        mode=mode, check_names=check_names, relation_filters=relation_filters
    ).unwrap()
    counts: RecordCounts = {}
    if checks:
        counts = storage.current_record_counts(checks, filters=filters, selections=selections).unwrap()
    participating = checks if selections is None else selections.keys()
    return Ok({name: counts.get(name, {}) for name in participating})


@unwrap_to_error
def query_records(
    *,
    mode: ModeName | None = None,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
    filters: RecordFilters = RecordFilters(),
    scope: RecordQueryScope = RecordQueryScope.current,
    limit: RecordLimit | None = None,
) -> Result[list[RecordDetails]]:
    """Return visible records in processing order, applying any limit last."""
    frontier = scope == RecordQueryScope.frontier
    records = _select_records(
        mode=mode,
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
    mode: ModeName | None,
    check_names: Sequence[CheckName],
    relation_filters: Sequence[RelationId],
    filters: RecordFilters,
    storage_limit: RecordLimit | None,
    obsolete: bool = False,
) -> Result[list[RecordDetails]]:
    """Select matching records in storage order, limiting the read only when safe."""
    checks, selections = _resolve_record_selection(
        mode=mode, check_names=check_names, relation_filters=relation_filters
    ).unwrap()
    if not checks:
        return Ok([])

    # Limit an unrestricted pending query in storage because its order is already final.
    if filters.statuses != {PENDING} or (
        selections is not None and any(selections[name].paths is not None for name in checks)
    ):
        storage_limit = None
    return storage.record_details(
        checks, filters=filters, selections=selections, obsolete=obsolete, limit=storage_limit
    )


@unwrap_to_error
def delete_records(
    *,
    mode: ModeName | None = None,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
    filters: RecordFilters = RecordFilters(),
    obsolete: bool = False,
) -> Result[RecordCount]:
    """Remove exactly the visible matches, treating record IDs as ordinary filters."""
    checks, selections = _resolve_record_selection(
        mode=mode, check_names=check_names, relation_filters=relation_filters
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
