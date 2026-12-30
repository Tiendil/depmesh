"""Save results for assessed versions or requeue current tasks."""

from collections.abc import Iterable, Mapping, Sequence

from llm_tool_cli.core.errors import EnvironmentErrors
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectConfigPath

from depmesh import storage
from depmesh.domain.entities import RelationId
from depmesh.filesets import read_file_digests
from depmesh.policies.entities import (
    PENDING,
    ActionRequest,
    ActionRequestConfig,
    ActionRequestId,
    PolicyName,
    TaskCount,
    TaskDetails,
    TaskFilters,
    TaskId,
    TaskQueryScope,
    TaskReport,
    TaskSelection,
    TaskStatus,
    TaskUpdate,
)
from depmesh.tasks.entities import ActionRequestCompletion
from depmesh.tasks.errors import (
    ActionRequestStatusNotAllowed,
    ActionRequestUnavailable,
    StaleTask,
    StatusNotAllowed,
    TaskNotCurrent,
)
from depmesh.tasks.listing import query_tasks
from depmesh.workspace import workspace


@unwrap_to_error
def mark_tasks(  # noqa: CFQ002 - Keep the handling of late results separate from shared task filters.
    status: TaskStatus,
    *,
    report: TaskReport | None,
    if_current: bool,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
    relation_filters: Sequence[RelationId],
    filters: TaskFilters,
) -> Result[TaskCount]:
    """Apply one status to all matches. With if_current, skip IDs outside the current selection."""
    tasks = _resolve_mark_targets(
        status,
        if_current=if_current,
        selection=selection,
        policy_names=policy_names,
        relation_filters=relation_filters,
        filters=filters,
    ).unwrap()
    changes = _calculate_result_changes((task, (status, report)) for task in tasks)
    storage.update_results(changes).unwrap()
    return Ok(TaskCount(len(changes)))


@unwrap_to_error
def complete_action_request(
    action_request_id: ActionRequestId,
    status: TaskStatus,
    *,
    report: TaskReport | None,
    config_path: ProjectConfigPath,
) -> Result[ActionRequestCompletion]:
    """Apply one allowed transition under the same cache lock as the lookup."""
    request = storage.find_action_request(action_request_id).unwrap()
    if request is None or request.options.config_path != config_path:
        return Err([ActionRequestUnavailable(action_request_id=action_request_id)])

    tasks = query_tasks(
        selection=None,
        policy_names=(),
        relation_filters=(),
        filters=TaskFilters(task_ids=frozenset({request.task_id})),
        scope=TaskQueryScope.current,
        fields=None,
        order_by=None,
        limit=None,
    ).unwrap()
    if not tasks:
        return Err([ActionRequestUnavailable(action_request_id=action_request_id)])
    (task,) = tasks
    processor = workspace.get().policies[task.policy].processor_for(task.status)
    if (
        not isinstance(processor, ActionRequestConfig)
        or ActionRequest.from_task(task, processor).digest != request.digest
    ):
        return Err([ActionRequestUnavailable(action_request_id=action_request_id)])
    if status not in processor.output:
        return Err([ActionRequestStatusNotAllowed(action_request_id=action_request_id, status=status)])

    changes = _calculate_result_changes([(task, (status, report))])
    storage.update_results(changes, completed_task=request.task_id).unwrap()
    return Ok(ActionRequestCompletion(tasks_changed=TaskCount(len(changes)), options=request.options))


@unwrap_to_error
def apply_decisions(
    batch: Sequence[TaskDetails], decisions: Mapping[TaskId, TaskUpdate], *, verify_files: bool
) -> Result[None]:
    """Apply validated decisions for the current frontier batch under the invocation's cache lock."""
    stale: set[TaskId] = set()
    if verify_files:
        paths = {path for task in batch for path in (task.source, task.target)}
        digests = read_file_digests(paths).unwrap()
        differing = storage.differing_current_tasks(
            {task.policy for task in batch}, digests=digests, ineligible=paths.difference(digests)
        ).unwrap()
        # Other tasks in the same policy can share an endpoint with this batch.
        stale = {stored.id for stored in differing.values()}

    changes = _calculate_result_changes((task, decisions[task.task_id]) for task in batch if task.task_id not in stale)
    storage.update_results(changes).unwrap()
    errors: EnvironmentErrors = [StaleTask(task_id=task.task_id) for task in batch if task.task_id in stale]
    return Err(errors) if errors else Ok(None)


@unwrap_to_error
def _resolve_mark_targets(
    status: TaskStatus,
    *,
    if_current: bool,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
    relation_filters: Sequence[RelationId],
    filters: TaskFilters,
) -> Result[list[TaskDetails]]:
    """Resolve matching tasks and report ineligible IDs and disallowed statuses together."""
    tasks = query_tasks(
        selection=selection,
        policy_names=policy_names,
        relation_filters=relation_filters,
        filters=filters,
        scope=TaskQueryScope.current,
        fields=None,
        order_by=None,
        limit=None,
    ).unwrap()
    policies = workspace.get().policies

    missing: frozenset[TaskId] = frozenset()
    if not if_current:
        # A current task may have been excluded by another filter, such as --status pending on a retry.
        missing = filters.task_ids.difference(task.task_id for task in tasks)
    if missing and policies:
        visible = storage.task_details(
            policies, filters=TaskFilters(task_ids=missing), selections=None, obsolete=False, limit=None
        ).unwrap()
        missing = missing.difference(task.task_id for task in visible)

    if missing and policies and status != PENDING:
        # Validate IDs independently of the caller's other filters, just as for current tasks.
        pending = TaskFilters(task_ids=missing, statuses=frozenset({PENDING}))
        retained = storage.task_details(policies, filters=pending, obsolete=True, selections=None, limit=None).unwrap()
        late_ids = frozenset(task.task_id for task in retained)
        missing = missing.difference(late_ids)
        if late_ids:
            late_tasks = query_tasks(
                selection=selection,
                policy_names=policy_names,
                relation_filters=relation_filters,
                filters=filters.model_copy(update={"task_ids": late_ids}),
                scope=TaskQueryScope.obsolete,
                fields=None,
                order_by=None,
                limit=None,
            ).unwrap()
            tasks.extend(late_tasks)

    errors: EnvironmentErrors = [TaskNotCurrent(task_id=task_id) for task_id in sorted(missing)]
    for name in dict.fromkeys(task.policy for task in tasks):
        if status not in policies[name].statuses:
            errors.append(StatusNotAllowed(policy=name, status=status))
    if errors:
        return Err(errors)
    return Ok(tasks)


def _calculate_result_changes(updates: Iterable[tuple[TaskDetails, TaskUpdate]]) -> dict[TaskId, TaskUpdate]:
    """Preserve omitted reports except when requeueing, and skip unchanged results."""
    changes: dict[TaskId, TaskUpdate] = {}
    for task, (status, report) in updates:
        if status == PENDING:
            result_report = None
        else:
            result_report = task.report if report is None else report
        if status != task.status or result_report != task.report:
            changes[task.task_id] = (status, result_report)
    return changes
