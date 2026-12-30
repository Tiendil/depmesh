"""Select or delete stored tasks without discovering pairs or reading digests."""

from collections.abc import Sequence

import pydantic
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh import storage
from depmesh.domain.entities import RelationId
from depmesh.expressions import SelectionInput
from depmesh.filesets import FilesetCatalog, SelectionExpression, fileset_cache
from depmesh.filesets.errors import UnknownFileset, UnknownFilesetArgument
from depmesh.policies.entities import (
    PENDING,
    FilesetExpression,
    PolicyDefinitions,
    PolicyFileSelection,
    PolicyName,
    TaskCount,
    TaskCounts,
    TaskDetails,
    TaskField,
    TaskFieldValue,
    TaskFilters,
    TaskLimit,
    TaskQueryScope,
    TaskSelection,
)
from depmesh.tasks.entities import FrontierListing, ResolvedTaskSelection
from depmesh.tasks.errors import InvalidFilesetExpression, StatusNotAllowed
from depmesh.tasks.frontier import frontier_ids
from depmesh.workspace import workspace

_selection_input: pydantic.TypeAdapter[SelectionExpression] = pydantic.TypeAdapter(SelectionInput)


def _parse_fileset_expression(text: FilesetExpression, catalog: FilesetCatalog) -> Result[SelectionExpression]:
    """Validate a direct selection like a fileset's files field, without running any sources."""
    try:
        expression = _selection_input.validate_python(text)
    except pydantic.ValidationError as error:
        reason = error.errors()[0]["msg"].removeprefix("Value error, ")
        return Err([InvalidFilesetExpression(reason=reason).with_cause(error)])

    validation = expression.validate_in_context(catalog.validation_context(in_fileset=True))
    if validation.is_err():
        problem = validation.unwrap_err()[0]
        # An unknown reference has its own argument diagnostic with the fileset name.
        if isinstance(problem, UnknownFileset):
            return Err([UnknownFilesetArgument(fileset=problem.fileset)])
        return Err([InvalidFilesetExpression(reason=problem.format_message())])
    return Ok(expression)


@unwrap_to_error
def resolve_task_selection(
    *,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
    relation_filters: Sequence[RelationId],
) -> Result[ResolvedTaskSelection]:
    """Resolve overrides once per invocation. No selection leaves stored tasks unrestricted."""
    project = workspace.get()
    policies = project.select_policies(policy_names=policy_names, relation_filters=relation_filters).unwrap()
    files = selection.files if selection is not None else None
    # Explicit paths are already resolved. Only expression text needs discovery.
    if isinstance(files, str):
        expression = _parse_fileset_expression(files, project.catalog).unwrap()
        with error_scope("fileset expression", environment=True):
            files = expression.discover_matches(frozenset()).unwrap().paths if policies else frozenset()

    selections: dict[PolicyName, PolicyFileSelection] = {}
    for name, policy in policies.items():
        paths = files
        match = policy.match
        if selection is not None:
            if paths is None and policy.files is not None:
                paths = fileset_cache.get().discover_fileset_matches(policy.files).unwrap().paths
            match = selection.match or match
        # Share the cache's immutable set of validated paths across policies.
        selections[name] = PolicyFileSelection.model_construct(paths=paths, match=match)

    candidates = [name for name, resolved in selections.items() if resolved.paths is None or resolved.paths]
    return Ok((candidates, selections))


@unwrap_to_error
def summarize_tasks(
    *,
    selection: ResolvedTaskSelection,
    filters: TaskFilters,
) -> Result[TaskCounts]:
    """Count current matches in policy declaration order, including policies with no matches."""
    policies, selections = selection
    counts: TaskCounts = {}
    if policies:
        counts = storage.current_task_counts(policies, filters=filters, selections=selections).unwrap()
    return Ok({name: counts.get(name, {}) for name in selections})


@unwrap_to_error
def query_tasks(  # noqa: CFQ002 - Keep query options separate from shared task filters.
    *,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
    relation_filters: Sequence[RelationId],
    filters: TaskFilters,
    scope: TaskQueryScope,
    fields: tuple[TaskField, ...] | None,
    order_by: tuple[TaskField, ...] | None,
    limit: TaskLimit | None,
) -> Result[list[TaskDetails]]:
    """Return ordered matches with reports when needed for ordering or the requested fields.

    Passing None for fields requests full tasks. Otherwise only selected fields are guaranteed for output.
    """
    resolved = resolve_task_selection(
        selection=selection, policy_names=policy_names, relation_filters=relation_filters
    ).unwrap()
    return query_selected_tasks(
        selection=resolved, filters=filters, scope=scope, fields=fields, order_by=order_by, limit=limit
    )


@unwrap_to_error
def query_selected_tasks(
    *,
    selection: ResolvedTaskSelection,
    filters: TaskFilters,
    scope: TaskQueryScope,
    fields: tuple[TaskField, ...] | None,
    order_by: tuple[TaskField, ...] | None,
    limit: TaskLimit | None,
) -> Result[list[TaskDetails]]:
    """Query one scope without reevaluating file selections shared by several reads."""
    frontier = scope == TaskQueryScope.frontier
    tasks = _select_tasks(
        selection=selection,
        filters=filters,
        obsolete=scope == TaskQueryScope.obsolete,
        storage_limit=None if frontier or order_by else limit,
    ).unwrap()

    project = workspace.get()
    policies = project.policies
    if frontier:
        tasks = _restrict_to_frontier(tasks, policies).unwrap()

    order_by_report = order_by is not None and TaskField.report in order_by
    if order_by_report:
        tasks = _with_reports(tasks).unwrap()

    _order_tasks(tasks, policies)
    if order_by:
        contexts = project.task_contexts(task.policy for task in tasks)

        def sort_key(task: TaskDetails) -> tuple[tuple[bool, TaskFieldValue], ...]:
            context = contexts[task.policy]
            values = (task.field_value(field, context) for field in order_by)
            return tuple((value is None, value) for value in values)

        # A stable sort preserves the default processing order when all requested fields tie.
        tasks.sort(key=sort_key)

    if limit is not None:
        tasks = tasks[:limit]
    if not order_by_report and (fields is None or TaskField.report in fields):
        return _with_reports(tasks)
    return Ok(tasks)


@unwrap_to_error
def processing_frontier(*, selection: ResolvedTaskSelection) -> Result[FrontierListing]:
    """Return tasks that can advance first, with their configured processors."""
    tasks = _select_tasks(selection=selection, filters=TaskFilters(), storage_limit=None, obsolete=False).unwrap()
    policies = workspace.get().policies
    processors = {}
    unresolved = []
    for task in tasks:
        policy = policies[task.policy]
        if task.status not in policy.statuses:
            return Err([StatusNotAllowed(policy=task.policy, status=task.status)])
        processor = policy.processor_for(task.status)
        if processor is not None:
            unresolved.append(task)
            processors[task.task_id] = processor

    ready = _restrict_to_frontier(unresolved, policies).unwrap()
    _order_tasks(ready, policies)
    return Ok([(task, processors[task.task_id]) for task in _with_reports(ready).unwrap()])


@unwrap_to_error
def _restrict_to_frontier(tasks: list[TaskDetails], policies: PolicyDefinitions) -> Result[list[TaskDetails]]:
    """Preserve input order and use all visible current pairs for paths between unresolved tasks."""
    if len(tasks) < 2:
        return Ok(tasks)

    pairs = storage.current_task_pairs(policies).unwrap()
    ready = frontier_ids(pairs, {task.task_id for task in tasks})
    return Ok([task for task in tasks if task.task_id in ready])


@unwrap_to_error
def _with_reports(tasks: list[TaskDetails]) -> Result[list[TaskDetails]]:
    """Load reports for tasks with results, preserving the input order."""
    ids_with_results = [task.task_id for task in tasks if task.status != PENDING]
    if not ids_with_results:
        return Ok(tasks)

    reports = storage.task_reports(ids_with_results).unwrap()
    return Ok(
        [
            task.model_copy(update={"report": reports[task.task_id]}) if task.task_id in reports else task
            for task in tasks
        ]
    )


def _select_tasks(
    *,
    selection: ResolvedTaskSelection,
    filters: TaskFilters,
    storage_limit: TaskLimit | None,
    obsolete: bool,
) -> Result[list[TaskDetails]]:
    """Select matching tasks in storage order, limiting the read only when safe."""
    policies, selections = selection
    if not policies:
        return Ok([])

    # Limit an unrestricted pending query in storage because its order is already final.
    if filters.statuses != {PENDING} or any(files.paths for files in selections.values()):
        storage_limit = None
    return storage.task_details(
        policies, filters=filters, selections=selections, obsolete=obsolete, limit=storage_limit
    )


@unwrap_to_error
def delete_tasks(
    *,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
    relation_filters: Sequence[RelationId],
    filters: TaskFilters,
    obsolete: bool,
) -> Result[TaskCount]:
    """Remove exactly the visible matches, treating task IDs as ordinary filters."""
    policies, selections = resolve_task_selection(
        selection=selection, policy_names=policy_names, relation_filters=relation_filters
    ).unwrap()
    if not policies:
        return Ok(TaskCount(0))
    return storage.delete_tasks(policies, filters=filters, selections=selections, obsolete=obsolete)


def delete_unconfigured_tasks() -> Result[TaskCount]:
    """Preserve every policy in the active configuration, independent of filters."""
    return storage.delete_tasks_except(workspace.get().policies.keys())


def _order_tasks(tasks: list[TaskDetails], policies: PolicyDefinitions) -> None:
    """Preserve queue order for pending work and within each status rank."""
    if all(task.status == PENDING for task in tasks):
        return

    names = {task.policy for task in tasks}
    ranks = {(name, status): rank for name in names for rank, status in enumerate(policies[name].statuses)}
    tasks.sort(key=lambda task: ranks.get((task.policy, task.status), len(ranks)))
