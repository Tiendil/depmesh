"""Select or delete stored tasks without discovering pairs or reading digests."""

from collections.abc import Sequence

from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh import storage
from depmesh.filesets import fileset_cache
from depmesh.policies.entities import (
    PENDING,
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
from depmesh.tasks.entities import FrontierListing, ProcessingState, ResolvedTaskSelection
from depmesh.tasks.errors import StatusNotAllowed
from depmesh.tasks.frontier import PrecedenceGraph, order_tasks
from depmesh.workspace import workspace


@unwrap_to_error
def resolve_task_selection(
    *,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
) -> Result[ResolvedTaskSelection]:
    """Resolve overrides once per invocation. No selection leaves stored tasks unrestricted."""
    project = workspace.get()
    policies = project.select_policies(policy_names=policy_names).unwrap()
    files = selection.files if selection is not None else None
    # Explicit paths are already resolved. Only expression text needs discovery.
    if isinstance(files, str):
        with error_scope("--fileset", environment=True):
            expression = project.parse_fileset_expression(files).unwrap()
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
    filters: TaskFilters,
    scope: TaskQueryScope,
    fields: tuple[TaskField, ...] | None,
    order_by: tuple[TaskField, ...] | None,
    limit: TaskLimit | None,
) -> Result[list[TaskDetails]]:
    """Return ordered matches with reports when needed for ordering or the requested fields.

    Passing None for fields requests full tasks. Otherwise only selected fields are guaranteed for output.
    """
    resolved = resolve_task_selection(selection=selection, policy_names=policy_names).unwrap()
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

    order_tasks(tasks, policies)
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
def load_processing_state(*, selection: ResolvedTaskSelection) -> Result[ProcessingState]:
    """Load the selected tasks and fixed graph once after any scan, under the writer lock."""
    tasks = _select_tasks(selection=selection, filters=TaskFilters(), storage_limit=None, obsolete=False).unwrap()
    policies = workspace.get().policies
    unresolved = {}
    for task in tasks:
        policy = policies[task.policy]
        if task.status not in policy.statuses:
            return Err([StatusNotAllowed(policy=task.policy, status=task.status)])
        processor = policy.processor_for(task.status)
        if processor is not None:
            unresolved[task.task_id] = (task, processor)

    # A decision can only advance an unresolved task. The set can never grow.
    graph = _load_precedence_graph(policies).unwrap() if len(unresolved) > 1 else PrecedenceGraph({})
    return Ok(ProcessingState(selected=TaskCount(len(tasks)), unresolved=unresolved, graph=graph, policies=policies))


@unwrap_to_error
def processing_frontier(state: ProcessingState) -> Result[FrontierListing]:
    """Recompute readiness against the committed decisions of this invocation."""
    ids = state.frontier_ids()
    if unread := state.tasks_with_unread_reports(ids):
        state.set_reports(_with_reports(unread).unwrap())
    if missing := state.missing_order_times(ids):
        state.set_order_times(storage.task_order_times(missing).unwrap())
    return Ok(state.frontier_listing(ids))


@unwrap_to_error
def _load_precedence_graph(policies: PolicyDefinitions) -> Result[PrecedenceGraph]:
    """Include paths through all visible tasks, even outside the selection."""
    pairs = storage.current_task_pairs(policies).unwrap()
    reverse_relations = {relation.reverse_id for relation in workspace.get().relations}
    return Ok(PrecedenceGraph.from_pairs(pairs, policies=policies, reverse_relations=reverse_relations))


@unwrap_to_error
def _restrict_to_frontier(tasks: list[TaskDetails], policies: PolicyDefinitions) -> Result[list[TaskDetails]]:
    """Preserve input order and use all visible current pairs for paths between unresolved tasks."""
    if len(tasks) < 2:
        return Ok(tasks)

    graph = _load_precedence_graph(policies).unwrap()
    ready = graph.frontier_ids({task.task_id for task in tasks})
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

    # Storage applies endpoint and fileset filters before the limit, in pending task order.
    if filters.statuses != {PENDING}:
        storage_limit = None
    return storage.task_details(
        policies, filters=filters, selections=selections, obsolete=obsolete, limit=storage_limit
    )


@unwrap_to_error
def delete_tasks(
    *,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
    filters: TaskFilters,
    obsolete: bool,
) -> Result[TaskCount]:
    """Remove exactly the visible matches, treating task IDs as ordinary filters."""
    policies, selections = resolve_task_selection(selection=selection, policy_names=policy_names).unwrap()
    if not policies:
        return Ok(TaskCount(0))
    return storage.delete_tasks(policies, filters=filters, selections=selections, obsolete=obsolete)


def delete_unconfigured_tasks() -> Result[TaskCount]:
    """Preserve every policy in the active configuration, independent of filters."""
    return storage.delete_tasks_except(workspace.get().policies.keys())
