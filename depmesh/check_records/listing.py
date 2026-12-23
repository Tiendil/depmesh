"""Select stored check records without discovering pairs or observing files."""

from collections.abc import Sequence

from llm_tool_cli.core.result import Ok, Result, unwrap_to_error

from depmesh import storage
from depmesh.check_records.query import resolve_check_selections
from depmesh.checks.entities import PENDING, CheckName, ModeName, RecordDetails, RecordFilters, RecordLimit
from depmesh.domain.entities import RelationId
from depmesh.workspace import workspace


@unwrap_to_error
def query_records(
    *,
    mode: ModeName | None = None,
    check_names: Sequence[CheckName] = (),
    relation_filters: Sequence[RelationId] = (),
    filters: RecordFilters = RecordFilters(),
    limit: RecordLimit | None = None,
) -> Result[list[RecordDetails]]:
    """Return visible current records in processing order, applying any limit last."""
    project = workspace.get()
    selections = None
    if mode is None:
        checks = project.select_checks(check_names=check_names, relation_filters=relation_filters).unwrap()
    else:
        selections = resolve_check_selections(
            mode, check_names=check_names, relation_filters=relation_filters
        ).unwrap()
        checks = {
            name: project.checks[name]
            for name, selection in selections.items()
            if selection.paths is None or selection.paths
        }
    if not checks:
        return Ok([])

    # Only limit in storage when its queue order is final and every returned pair qualifies.
    if filters.statuses == {PENDING} and (
        selections is None or all(selections[name].paths is None for name in checks)
    ):
        return storage.current_record_details(checks, filters=filters, limit=limit)

    records = storage.current_record_details(checks, filters=filters, selections=selections).unwrap()
    if selections is not None:
        records = [
            record
            for record in records
            if selections[record.check].matches_pair(source=record.source, target=record.target)
        ]

    # Storage supplies FIFO order. A stable sort preserves it within each status rank.
    if any(record.status != PENDING for record in records):
        ranks = {(name, status): rank for name, check in checks.items() for rank, status in enumerate(check.statuses)}
        records.sort(key=lambda record: ranks.get((record.check, record.status), len(ranks)))
    return Ok(records if limit is None else records[:limit])
