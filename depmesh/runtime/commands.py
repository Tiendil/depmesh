from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from datetime import timedelta

from llm_tool_cli.cli import errors as cli_errors
from llm_tool_cli.config.project import project_config
from llm_tool_cli.config.runtime import runtime_config
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.output import output
from llm_tool_cli.paths import PathInput, ProjectPathId, ProjectRootPath, normalize_path, resolve_project_root
from llm_tool_cli.paths.errors import InvalidProjectPath
from llm_tool_cli.protocol.logic_cells.base import LogicCell

from depmesh import tasks
from depmesh.discovery.entities import DependencyMatches
from depmesh.discovery.errors import UnknownRelationFilter
from depmesh.discovery.query import collect_dependency_matches, resolve_dependency_matches
from depmesh.domain.entities import ArtifactId, RelationDirection, RelationId
from depmesh.filesets import fileset_cache
from depmesh.filesets.entities import FilesetName, ResolvedProperties
from depmesh.filesets.errors import UnknownFilesetArgument
from depmesh.policies.entities import (
    ActionRequestId,
    EndpointMatch,
    PolicyName,
    ProcessingLimits,
    ProcessingOptions,
    TaskCutoff,
    TaskDirectory,
    TaskField,
    TaskFilters,
    TaskId,
    TaskLimit,
    TaskQueryScope,
    TaskReport,
    TaskSelection,
    TaskStatus,
)
from depmesh.processing import process
from depmesh.processing.errors import ActionRequestContinuationFailed
from depmesh.protocol.cells import (
    ActionRequestCell,
    DependenciesCell,
    FilesetMembersCell,
    FilesetMembershipsCell,
    TaskProcessCell,
    TaskScanCell,
    TasksCell,
    TaskSummaryCell,
    fileset_cell,
    relation_cells,
    task_delete_cell,
    task_mark_cell,
)
from depmesh.workspace import Workspace, workspace


@unwrap_to_error
def dependencies(
    artifacts: list[ArtifactId],
    relation_filters: Sequence[RelationId],
    *,
    cwd: PathInput,
) -> Result[None]:
    compiled_workspace, root = _artifact_query_context().unwrap()
    relation_ids = selected_relation_ids(compiled_workspace.directions_by_id, relation_filters).unwrap()
    identities = normalize_input_artifacts(artifacts, root, cwd=cwd, allow_trailing_separator=False).unwrap()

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
def scan_tasks(
    *,
    policy_names: Sequence[PolicyName],
    relation_filters: Sequence[RelationId],
) -> Result[None]:
    """Present the committed scan statistics in configured status order."""
    selection = tasks.resolve_task_selection(
        selection=TaskSelection(files=None, match=None), policy_names=policy_names, relation_filters=relation_filters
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
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
    relation_filters: Sequence[RelationId],
) -> Result[None]:
    selection = selection or TaskSelection(files=None, match=None)
    resolved = tasks.resolve_task_selection(
        selection=selection,
        policy_names=policy_names,
        relation_filters=relation_filters,
    ).unwrap()
    if scan:
        tasks.scan(selection=resolved).unwrap()
    result = process(limits=limits, selection=resolved).unwrap()
    counts = tasks.summarize_tasks(selection=resolved, filters=TaskFilters()).unwrap()
    cells: list[LogicCell] = [
        TaskProcessCell(result=result),
        TaskSummaryCell(statuses_by_policy=_ordered_status_counts(counts)),
    ]
    if result.action_request is not None:
        options = ProcessingOptions(
            config_path=project_config.get().config_path,
            policy_names=tuple(dict.fromkeys(policy_names)),
            relation_filters=tuple(dict.fromkeys(relation_filters)),
            selection=selection,
            scan=scan,
            limits=limits,
        )
        request_id = tasks.issue_action_request(result.action_request, options).unwrap()
        cells.append(
            ActionRequestCell(
                action_request_id=request_id,
                request=result.action_request,
                config_path=options.config_path,
                cache_dir=runtime_config.get().cache_dir,
            )
        )
    return output.get().emit(cells)


@unwrap_to_error
def complete_action_request(
    action_request_id: ActionRequestId, status: TaskStatus, *, report: TaskReport | None, no_continue: bool
) -> Result[None]:
    completion = tasks.complete_action_request(
        action_request_id, status, report=report, config_path=project_config.get().config_path
    ).unwrap()
    output.get().emit([task_mark_cell(completion.tasks_changed)]).unwrap()
    if no_continue:
        return Ok(None)

    options = completion.options
    result = process_tasks(
        scan=options.scan,
        limits=options.limits,
        selection=options.selection,
        policy_names=options.policy_names,
        relation_filters=options.relation_filters,
    )
    if result.is_err():
        return Err([*result.unwrap_err(), ActionRequestContinuationFailed(action_request_id=action_request_id)])
    return result


@unwrap_to_error
def summarize_tasks(  # noqa: CFQ002 - Keep raw options separate until endpoint normalization builds TaskFilters.
    *,
    cwd: PathInput,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
    relation_filters: Sequence[RelationId],
    sources: Sequence[ArtifactId],
    targets: Sequence[ArtifactId],
    statuses: Sequence[TaskStatus],
    task_ids: Sequence[TaskId],
    older_than: timedelta | None,
) -> Result[None]:
    """Present current task counts across scans, including an empty selection."""
    _, root = _artifact_query_context().unwrap()
    filters = normalize_task_filters(
        root=root,
        cwd=cwd,
        sources=sources,
        targets=targets,
        statuses=statuses,
        task_ids=task_ids,
        older_than=older_than,
    ).unwrap()
    resolved = tasks.resolve_task_selection(
        selection=selection, policy_names=policy_names, relation_filters=relation_filters
    ).unwrap()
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
def query_tasks(  # noqa: CFQ002 - Keep raw options separate until endpoint normalization builds TaskFilters.
    *,
    cwd: PathInput,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
    relation_filters: Sequence[RelationId],
    sources: Sequence[ArtifactId],
    targets: Sequence[ArtifactId],
    statuses: Sequence[TaskStatus],
    task_ids: Sequence[TaskId],
    older_than: timedelta | None,
    scope: TaskQueryScope,
    fields: tuple[TaskField, ...] | None,
    order_by: tuple[TaskField, ...] | None,
    limit: TaskLimit | None,
) -> Result[None]:
    """Normalize endpoint filters and describe each stored task using the active configuration."""
    project, root = _artifact_query_context().unwrap()
    filters = normalize_task_filters(
        root=root,
        cwd=cwd,
        sources=sources,
        targets=targets,
        statuses=statuses,
        task_ids=task_ids,
        older_than=older_than,
    ).unwrap()
    matches = tasks.query_tasks(
        selection=selection,
        policy_names=policy_names,
        relation_filters=relation_filters,
        filters=filters,
        scope=scope,
        fields=fields,
        order_by=order_by,
        limit=limit,
    ).unwrap()
    policies = project.task_contexts(task.policy for task in matches)
    return output.get().emit([TasksCell(tasks=tuple(matches), policies=policies, fields=fields)])


@unwrap_to_error
def mark_tasks(  # noqa: CFQ002 - Keep raw options separate until endpoint normalization builds TaskFilters.
    status: TaskStatus,
    *,
    cwd: PathInput,
    report: TaskReport | None,
    if_current: bool,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
    relation_filters: Sequence[RelationId],
    sources: Sequence[ArtifactId],
    targets: Sequence[ArtifactId],
    statuses: Sequence[TaskStatus],
    task_ids: Sequence[TaskId],
    older_than: timedelta | None,
) -> Result[None]:
    """Report only the changes committed for this selection."""
    _, root = _artifact_query_context().unwrap()
    filters = normalize_task_filters(
        root=root,
        cwd=cwd,
        sources=sources,
        targets=targets,
        statuses=statuses,
        task_ids=task_ids,
        older_than=older_than,
    ).unwrap()
    changed = tasks.mark_tasks(
        status,
        report=report,
        if_current=if_current,
        selection=selection,
        policy_names=policy_names,
        relation_filters=relation_filters,
        filters=filters,
    ).unwrap()
    return output.get().emit([task_mark_cell(changed)])


@unwrap_to_error
def delete_tasks(  # noqa: CFQ002 - Keep raw options separate until endpoint normalization builds TaskFilters.
    *,
    cwd: PathInput,
    selection: TaskSelection | None,
    policy_names: Sequence[PolicyName],
    relation_filters: Sequence[RelationId],
    sources: Sequence[ArtifactId],
    targets: Sequence[ArtifactId],
    statuses: Sequence[TaskStatus],
    task_ids: Sequence[TaskId],
    older_than: timedelta | None,
    obsolete: bool,
) -> Result[None]:
    """Apply the same filters as the query preview and report committed deletions."""
    _, root = _artifact_query_context().unwrap()
    filters = normalize_task_filters(
        root=root,
        cwd=cwd,
        sources=sources,
        targets=targets,
        statuses=statuses,
        task_ids=task_ids,
        older_than=older_than,
    ).unwrap()
    removed = tasks.delete_tasks(
        selection=selection,
        policy_names=policy_names,
        relation_filters=relation_filters,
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
def normalize_task_artifacts(
    artifacts: Sequence[ArtifactId], *, match: EndpointMatch | None, cwd: PathInput
) -> Result[TaskSelection]:
    """Resolve explicit file arguments relative to the invocation directory."""
    _, root = _artifact_query_context().unwrap()
    paths = normalize_input_artifacts(artifacts, root, cwd=cwd, allow_trailing_separator=False).unwrap()
    return Ok(TaskSelection(files=frozenset(paths), match=match))


@unwrap_to_error
def normalize_task_directory(
    directory: ArtifactId, *, match: EndpointMatch | None, cwd: PathInput
) -> Result[TaskSelection]:
    """Allow a trailing directory separator without requiring the directory to exist."""
    _, root = _artifact_query_context().unwrap()
    (path,) = normalize_input_artifacts([directory], root, cwd=cwd, allow_trailing_separator=True).unwrap()
    return Ok(TaskSelection(files=TaskDirectory(directory=path), match=match))


@unwrap_to_error
def normalize_task_filters(  # noqa: CFQ002 - Path resolution needs both root and cwd alongside the five filters.
    *,
    root: ProjectRootPath,
    cwd: PathInput,
    sources: Sequence[ArtifactId],
    targets: Sequence[ArtifactId],
    statuses: Sequence[TaskStatus],
    task_ids: Sequence[TaskId],
    older_than: timedelta | None,
) -> Result[TaskFilters]:
    """Match stored values identically for all commands that filter tasks."""
    updated_before = None
    if older_than is not None:
        age_us = older_than // timedelta(microseconds=1)
        updated_before = TaskCutoff(time.time_ns() // 1000 - age_us)
    return Ok(
        TaskFilters(
            sources=frozenset(
                normalize_input_artifacts(sources, root, cwd=cwd, allow_trailing_separator=False).unwrap()
            ),
            targets=frozenset(
                normalize_input_artifacts(targets, root, cwd=cwd, allow_trailing_separator=False).unwrap()
            ),
            statuses=frozenset(statuses),
            task_ids=frozenset(task_ids),
            updated_before=updated_before,
        )
    )


def relations() -> Result[None]:
    directions = tuple(workspace.get().directions_by_id.values())
    return output.get().emit(list(relation_cells(directions)))


def list_filesets() -> Result[None]:
    definitions = sorted(workspace.get().catalog.definitions.items())
    return output.get().emit([fileset_cell(name, definition.properties) for name, definition in definitions])


@unwrap_to_error
def list_fileset_members(name: FilesetName) -> Result[None]:
    """Enumerate only the requested fileset, with its own resolved properties."""
    if name not in workspace.get().catalog.fileset_names:
        return Err([UnknownFilesetArgument(fileset=name)])
    cache = fileset_cache.get()
    members = {}
    for partition in cache.discover_fileset(name).unwrap():
        for path in partition.files:
            state = cache.file_state(path).unwrap()
            assert state is not None  # Discovery includes only eligible paths.
            members[path] = (state, partition.properties)
    return output.get().emit([FilesetMembersCell(fileset=name, members=dict(sorted(members.items())))])


@unwrap_to_error
def inspect_fileset_memberships(artifacts: list[ArtifactId], *, cwd: PathInput) -> Result[None]:
    compiled_workspace, root = _artifact_query_context().unwrap()
    identities = normalize_input_artifacts(artifacts, root, cwd=cwd, allow_trailing_separator=False).unwrap()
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
def _artifact_query_context() -> Result[tuple[Workspace, ProjectRootPath]]:
    """Resolve the active project root before checking filters or artifact arguments."""
    compiled_workspace = workspace.get()
    root = resolve_project_root(project_config.get().project_dir).unwrap()
    return Ok((compiled_workspace, root))


@unwrap_to_error
def normalize_input_artifacts(
    artifacts: Sequence[ArtifactId],
    root: ProjectRootPath,
    *,
    cwd: PathInput | None,
    allow_trailing_separator: bool,
) -> Result[list[ProjectPathId]]:
    """Resolve command arguments to distinct, sorted project identities."""
    identities: set[ProjectPathId] = set()
    for artifact in artifacts:
        candidate = artifact
        if allow_trailing_separator and artifact.startswith("@/"):
            candidate = ArtifactId("@/" + artifact.removeprefix("@/").rstrip("/"))
        normalized = normalize_path(candidate, root, cwd=cwd)
        if normalized.is_err(InvalidProjectPath):
            (error,) = normalized.unwrap_err()
            assert isinstance(error, InvalidProjectPath)
            if candidate != artifact and error.path == candidate:
                error = InvalidProjectPath(path=artifact)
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

    selected: set[RelationId] = set()
    for relation_filter in relation_filters:
        direction = directions_by_id.get(relation_filter)
        if direction is None:
            return Err([UnknownRelationFilter(relation=relation_filter)])
        selected.add(direction.id)
    return Ok(selected)
