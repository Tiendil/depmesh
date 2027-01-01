from __future__ import annotations

import time
from collections.abc import Iterable, Mapping, Sequence
from datetime import timedelta

from llm_tool_cli.cli import errors as cli_errors
from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.errors import EnvironmentErrors, error_scope
from llm_tool_cli.core.result import Err, Ok, Result, UnwrapError, unwrap_to_error
from llm_tool_cli.output import output
from llm_tool_cli.paths import PathInput, ProjectPathId, ProjectRootPath, normalize_path
from llm_tool_cli.paths.errors import InvalidProjectPath
from llm_tool_cli.protocol.logic_cells.base import LogicCell
from llm_tool_cli.runtime import runtime_config

from depmesh import tasks
from depmesh.discovery.entities import DependencyMatches
from depmesh.discovery.errors import UnknownRelationFilter
from depmesh.discovery.query import collect_dependency_matches, resolve_dependency_matches
from depmesh.domain.entities import ArtifactId, RelationDirection, RelationId
from depmesh.filesets import FilesetSelection, fileset_cache
from depmesh.filesets.entities import FilesetName, ResolvedProperties
from depmesh.policies.entities import (
    ActionRequestId,
    FilesetExpression,
    PolicyName,
    ProcessingLimits,
    ProcessingOptions,
    TaskCutoff,
    TaskField,
    TaskFiles,
    TaskFilters,
    TaskId,
    TaskLimit,
    TaskQueryScope,
    TaskReport,
    TaskSelection,
    TaskStatus,
)
from depmesh.processing import ProcessingProgress, process
from depmesh.processing.errors import ActionRequestContinuationFailed
from depmesh.protocol.cells import (
    ActionRequestCell,
    DependenciesCell,
    FilesetMembersCell,
    FilesetMembershipsCell,
    PolicyCell,
    RelationsCell,
    TaskProcessCell,
    TaskScanCell,
    TasksCell,
    TaskSummaryCell,
    fileset_cell,
    task_delete_cell,
    task_mark_cell,
)
from depmesh.workspace import workspace


@unwrap_to_error
def dependencies(
    artifacts: list[ArtifactId],
    relation_filters: Sequence[RelationId],
    *,
    cwd: PathInput,
) -> Result[None]:
    compiled_workspace = workspace.get()
    root = project_config.get().project_dir
    relation_ids = selected_relation_ids(compiled_workspace.directions_by_id, relation_filters).unwrap()
    identities = normalize_input_artifacts(artifacts, root, cwd=cwd).unwrap()

    matches: DependencyMatches = {}
    for identity in identities:
        collect_dependency_matches(
            compiled_workspace.relations, identity, relation_ids=relation_ids, matches=matches
        ).unwrap()

    result = resolve_dependency_matches(matches).unwrap()
    return output.get().emit(
        [DependenciesCell(result=result, directions=tuple(compiled_workspace.directions_by_id.values()))]
    )


@unwrap_to_error
def scan_tasks(*, policy_names: Sequence[PolicyName]) -> Result[None]:
    """Present the committed scan statistics in configured status order."""
    selection = tasks.resolve_task_selection(
        selection=TaskSelection(files=None, match=None), policy_names=policy_names
    ).unwrap()
    result = tasks.scan(selection=selection).unwrap()
    summary = TaskScanCell(
        statuses_by_policy=_ordered_status_counts(result.statuses_by_policy),
        files_examined=result.files_examined,
        tasks_created=result.tasks_created,
        tasks_removed=result.tasks_removed,
    )
    return output.get().emit([summary])


@unwrap_to_error
def process_tasks(
    *,
    scan: bool,
    limits: ProcessingLimits,
    files: TaskFiles | None,
    policy_names: Sequence[PolicyName],
) -> Result[None]:
    # An empty filter would select every policy, including when resuming a saved request.
    if not policy_names:
        return Err([cli_errors.InvalidArguments(reason="tasks process requires at least one policy name.")])
    resolved = tasks.resolve_task_selection(
        selection=TaskSelection(files=files, match=None), policy_names=policy_names
    ).unwrap()
    progress = ProcessingProgress()
    result = None
    request_id = None
    try:
        result = process(limits=limits, selection=resolved, scan=scan, progress=progress).unwrap()
        counts = tasks.summarize_tasks(selection=resolved, filters=TaskFilters()).unwrap()
        cells: list[LogicCell] = [
            TaskProcessCell(result=result),
            TaskSummaryCell(statuses_by_policy=_ordered_status_counts(counts)),
        ]
        if (request := result.action_request) is not None:
            options = ProcessingOptions(
                config_path=project_config.get().config_path,
                policy_names=tuple(dict.fromkeys(policy_names)),
                files=files,
                scan=scan,
                limits=limits,
            )
            request_id = tasks.issue_action_request(request, options).unwrap()
            cells.append(
                ActionRequestCell(
                    action_request_id=request_id,
                    request=request,
                    config_path=options.config_path,
                    cache_dir=runtime_config.get().cache.root,
                )
            )
    except UnwrapError:
        progress.failed(result)
        raise
    progress.finished(result, request_id=request_id, limits=limits)
    return output.get().emit(cells)


@unwrap_to_error
def complete_action_request(
    action_request_id: ActionRequestId, status: TaskStatus, *, report: TaskReport | None, no_continue: bool
) -> Result[None]:
    completion = tasks.complete_action_request(
        action_request_id, status, report=report, config_path=project_config.get().config_path
    ).unwrap()
    ProcessingProgress.action_request_completed(action_request_id, status)
    output.get().emit([task_mark_cell(completion.tasks_changed)]).unwrap()
    if no_continue:
        return Ok(None)

    options = completion.options
    result = process_tasks(
        scan=options.scan,
        limits=options.limits,
        files=options.files,
        policy_names=options.policy_names,
    )
    if result.is_err():
        return Err([*result.unwrap_err(), ActionRequestContinuationFailed(action_request_id=action_request_id)])
    return result


@unwrap_to_error
def summarize_tasks(
    *,
    filters: TaskFilters,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
) -> Result[None]:
    """Present current task counts across scans, including an empty selection."""
    resolved = tasks.resolve_task_selection(selection=selection, policy_names=policy_names).unwrap()
    counts = tasks.summarize_tasks(selection=resolved, filters=filters).unwrap()
    return output.get().emit([TaskSummaryCell(statuses_by_policy=_ordered_status_counts(counts))])


def _ordered_status_counts(
    counts_by_policy: Mapping[PolicyName, Mapping[TaskStatus, int]],
) -> dict[PolicyName, dict[TaskStatus, int]]:
    """Keep policy order and list removed statuses alphabetically after configured ones."""
    policies = workspace.get().policies
    statuses_by_policy = {}
    for name, counts in counts_by_policy.items():
        configured = policies[name].statuses
        order = (*configured, *sorted(counts.keys() - set(configured)))
        statuses_by_policy[name] = {status: counts[status] for status in order if status in counts}
    return statuses_by_policy


@unwrap_to_error
def query_tasks(  # noqa: CFQ002 - Keep ordering, projection and scope separate from task filters.
    *,
    filters: TaskFilters,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
    scope: TaskQueryScope,
    fields: tuple[TaskField, ...] | None,
    order_by: tuple[TaskField, ...] | None,
    limit: TaskLimit | None,
) -> Result[None]:
    """Describe each stored task using the active configuration."""
    matches = tasks.query_tasks(
        selection=selection,
        policy_names=policy_names,
        filters=filters,
        scope=scope,
        fields=fields,
        order_by=order_by,
        limit=limit,
    ).unwrap()
    policies = workspace.get().task_contexts(task.policy for task in matches)
    return output.get().emit([TasksCell(tasks=tuple(matches), policies=policies, fields=fields)])


@unwrap_to_error
def mark_tasks(
    status: TaskStatus,
    *,
    filters: TaskFilters,
    report: TaskReport | None,
    allow_late: bool,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
) -> Result[None]:
    """Report only the changes committed for this selection."""
    changed = tasks.mark_tasks(
        status,
        report=report,
        allow_late=allow_late,
        selection=selection,
        policy_names=policy_names,
        filters=filters,
    ).unwrap()
    return output.get().emit([task_mark_cell(changed)])


@unwrap_to_error
def delete_tasks(
    *,
    filters: TaskFilters,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
    obsolete: bool,
) -> Result[None]:
    """Apply the same filters as the query preview and report committed deletions."""
    removed = tasks.delete_tasks(
        selection=selection,
        policy_names=policy_names,
        filters=filters,
        obsolete=obsolete,
    ).unwrap()
    return output.get().emit([task_delete_cell(removed)])


@unwrap_to_error
def delete_unconfigured_tasks() -> Result[None]:
    """Report removals for policy names absent from the active configuration."""
    removed = tasks.delete_unconfigured_tasks().unwrap()
    return output.get().emit([task_delete_cell(removed)])


@unwrap_to_error
def normalize_task_filters(
    *,
    cwd: PathInput,
    sources: Sequence[ArtifactId],
    targets: Sequence[ArtifactId],
    statuses: Sequence[TaskStatus],
    task_ids: Sequence[TaskId],
    older_than: timedelta | None,
) -> Result[TaskFilters]:
    """Match stored values identically for all commands that filter tasks."""
    root = project_config.get().project_dir
    updated_before = None
    if older_than is not None:
        age_us = older_than // timedelta(microseconds=1)
        updated_before = TaskCutoff(time.time_ns() // 1000 - age_us)
    return Ok(
        TaskFilters(
            sources=frozenset(normalize_input_artifacts(sources, root, cwd=cwd).unwrap()),
            targets=frozenset(normalize_input_artifacts(targets, root, cwd=cwd).unwrap()),
            statuses=frozenset(statuses),
            task_ids=frozenset(task_ids),
            updated_before=updated_before,
        )
    )


def relations() -> Result[None]:
    pairs = sorted(workspace.get().relations, key=lambda relation: relation.id)
    return output.get().emit([RelationsCell(relations=tuple(pairs))] if pairs else [])


@unwrap_to_error
def list_policies(*, policy_names: Sequence[PolicyName]) -> Result[None]:
    """Describe the selected definitions without evaluating their filesets or accessing tasks."""
    policies = workspace.get().select_policies(policy_names=policy_names).unwrap()
    return output.get().emit([PolicyCell(name=name, definition=policy) for name, policy in policies.items()])


def list_filesets() -> Result[None]:
    definitions = sorted(workspace.get().catalog.definitions.items())
    return output.get().emit([fileset_cell(name, definition.properties) for name, definition in definitions])


@unwrap_to_error
def list_fileset_members(expression: FilesetExpression) -> Result[None]:
    """Only a single named fileset defines properties for the resulting paths."""
    with error_scope("filesets members", environment=True):
        selection = workspace.get().parse_fileset_expression(expression).unwrap()
    cache = fileset_cache.get()
    entries: Iterable[tuple[ProjectPathId, ResolvedProperties]]
    name: FilesetName | None
    if isinstance(selection, FilesetSelection):
        name = selection.fileset
        partitions = cache.discover_fileset(name).unwrap()
        entries = ((path, part.properties) for part in partitions for path in part.files)
    else:
        name = None
        with error_scope("fileset expression", environment=True):
            paths = selection.discover_matches(frozenset()).unwrap().paths
        no_properties: ResolvedProperties = {}
        entries = ((path, no_properties) for path in paths)

    members = {}
    for path, properties in entries:
        state = cache.file_state(path).unwrap()
        assert state is not None  # Discovery includes only eligible paths.
        members[path] = (state, properties)
    return output.get().emit([FilesetMembersCell(fileset=name, members=dict(sorted(members.items())))])


@unwrap_to_error
def inspect_fileset_memberships(artifacts: list[ArtifactId], *, cwd: PathInput) -> Result[None]:
    compiled_workspace = workspace.get()
    root = project_config.get().project_dir
    identities = normalize_input_artifacts(artifacts, root, cwd=cwd).unwrap()
    fileset_names = sorted(compiled_workspace.catalog.fileset_names)
    cache = fileset_cache.get()
    cells: list[LogicCell] = []
    for identity in identities:
        state = cache.file_state(identity).unwrap()
        if state is None:
            continue

        memberships: dict[FilesetName, ResolvedProperties] = {}
        with error_scope("fileset query", environment=True):
            for name in fileset_names:
                properties = cache.resolve_member_properties(name, identity).unwrap()
                if properties is not None:
                    memberships[name] = properties
        if memberships:
            cells.append(FilesetMembershipsCell(artifact=identity, state=state, memberships=memberships))

    return output.get().emit(cells)


@unwrap_to_error
def normalize_input_artifacts(
    artifacts: Sequence[ArtifactId],
    root: ProjectRootPath,
    *,
    cwd: PathInput | None,
) -> Result[list[ProjectPathId]]:
    """Resolve command arguments to distinct, sorted project identities."""
    identities: set[ProjectPathId] = set()
    for artifact in artifacts:
        normalized = normalize_path(artifact, root, cwd=cwd)
        if normalized.is_err(InvalidProjectPath):
            (error,) = normalized.unwrap_err()
            assert isinstance(error, InvalidProjectPath)
            return Err([cli_errors.InvalidArguments(reason=error.format_message())])
        identities.add(normalized.unwrap())
    return Ok(sorted(identities))


def selected_relation_ids(
    directions_by_id: Mapping[RelationId, RelationDirection],
    relation_filters: Sequence[RelationId] | None,
) -> Result[set[RelationId]]:
    """Select all directions when the command supplies no filters."""
    if not relation_filters:
        return Ok(set(directions_by_id))

    selected = dict.fromkeys(relation_filters)
    problems: EnvironmentErrors = [
        UnknownRelationFilter(relation=relation_id) for relation_id in selected if relation_id not in directions_by_id
    ]
    if problems:
        return Err(problems)
    return Ok(set(selected))
