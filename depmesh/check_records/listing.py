"""Select stored check records without discovering pairs or observing files."""

from collections.abc import Collection, Sequence

from llm_tool_cli.core.result import Ok, Result, unwrap_to_error

from depmesh import storage
from depmesh.check_records.frontier import frontier_ids
from depmesh.check_records.query import resolve_check_selections
from depmesh.checks.entities import (
    PENDING,
    CheckDefinitions,
    CheckName,
    ModeName,
    RecordDetails,
    RecordFilters,
    RecordLimit,
)
from depmesh.domain.entities import RelationId
from depmesh.workspace import workspace


@unwrap_to_error
def query_records(
    *,
    mode: ModeName | None = None,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
    filters: RecordFilters = RecordFilters(),
    frontier: bool = False,
    limit: RecordLimit | None = None,
) -> Result[list[RecordDetails]]:
    """Return visible current records in processing order, applying any limit last."""
    records = _select_records(
        mode=mode,
        check_names=check_names,
        relation_filters=relation_filters,
        filters=filters,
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
) -> Result[list[RecordDetails]]:
    """Select matching records in storage order, limiting the read only when safe."""
    checks: Collection[CheckName]
    selections = None
    if mode is None:
        checks = workspace.get().select_checks(check_names=check_names, relation_filters=relation_filters).unwrap()
    else:
        selections = resolve_check_selections(
            mode, check_names=check_names, relation_filters=relation_filters
        ).unwrap()
        checks = [name for name, selection in selections.items() if selection.paths is None or selection.paths]
    if not checks:
        return Ok([])

    # A storage limit requires final queue order and no further pair filtering.
    if filters.statuses == {PENDING} and (
        selections is None or all(selections[name].paths is None for name in checks)
    ):
        return storage.current_record_details(checks, filters=filters, limit=storage_limit)

    records = storage.current_record_details(checks, filters=filters, selections=selections).unwrap()
    if selections is not None:
        records = [
            record
            for record in records
            if selections[record.check].matches_pair(source=record.source, target=record.target)
        ]
    return Ok(records)


def _order_records(records: list[RecordDetails], checks: CheckDefinitions) -> None:
    """Preserve queue order for pending work and within each status rank."""
    if all(record.status == PENDING for record in records):
        return

    names = {record.check for record in records}
    ranks = {(name, status): rank for name in names for rank, status in enumerate(checks[name].statuses)}
    records.sort(key=lambda record: ranks.get((record.check, record.status), len(ranks)))
