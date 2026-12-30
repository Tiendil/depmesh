from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pydantic
import typer
from llm_tool_cli.cli import errors as cli_errors
from llm_tool_cli.cli.application import create_app
from llm_tool_cli.cli.commands.cache import register_cache_clean_command
from llm_tool_cli.cli.commands.initialization import register_init_command
from llm_tool_cli.cli.commands.skills import register_skill_command
from llm_tool_cli.cli.commands.version import register_version_command
from llm_tool_cli.cli.context import command_context
from llm_tool_cli.config import load_project_config, project_context
from llm_tool_cli.core import settings
from llm_tool_cli.core.entities import ToolName
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result
from llm_tool_cli.paths import PathInput, ProjectPathId

from depmesh.cli.entities import (
    ActionRequestIdArgument,
    AllTasksOption,
    ArtifactsArgument,
    AtMostOption,
    DirectoryOption,
    FieldsOption,
    FilesetArgument,
    FilesetOption,
    FilesFromOption,
    FrontierOption,
    IfCurrentOption,
    JobsOption,
    LaunchWindowOption,
    LimitOption,
    MatchOption,
    MaxDispatchesOption,
    NoContinueOption,
    OlderThanOption,
    OrderByOption,
    OutdatedOption,
    PolicyOption,
    ProcessFrontierOption,
    RelationOption,
    ReportOption,
    ScanOption,
    SourceOption,
    StatusArgument,
    StatusOption,
    TargetOption,
    TaskArtifactsArgument,
    TaskOption,
    UnconfiguredOption,
)
from depmesh.cli.errors import FileListReadFailed, ReportReadFailed
from depmesh.domain.entities import ArtifactId, FilesetName
from depmesh.filesets import FilesetCache, fileset_cache, parse_selected_paths
from depmesh.policies.entities import (
    PENDING,
    DispatchCount,
    EndpointMatch,
    JobCount,
    ProcessingLimits,
    TaskField,
    TaskLimit,
    TaskQueryScope,
    TaskReport,
    TaskSelection,
    TaskStatus,
)
from depmesh.protocol import SkillDocument
from depmesh.runtime import commands
from depmesh.storage import Storage, selected_cache, storage
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace

app = create_app(help="Discover dependencies and process tasks for related files.")
filesets_app = typer.Typer(
    help="List filesets, enumerate members and inspect artifact memberships.", no_args_is_help=True
)
app.add_typer(filesets_app, name="filesets")
tasks_app = typer.Typer(
    help="Manage tasks in the project cache. Each task applies one policy to specific versions of two related files.",
    no_args_is_help=True,
)
app.add_typer(tasks_app, name="tasks")
cache_app = typer.Typer(help="Manage the selected Depmesh cache.", no_args_is_help=True)
app.add_typer(cache_app, name="cache")
register_cache_clean_command(
    cache_app,
    cache_factory=lambda context: Ok(selected_cache()),
    help=(
        "Delete the current project's cache without confirmation, including pending tasks and retained results. "
        "Use --global for shared data only or --all for shared data and every project."
    ),
)
register_skill_command(app, package="depmesh.skills", documents=SkillDocument)
register_version_command(app, distribution="depmesh")
register_init_command(app, config_class=Config, package="depmesh.workspace", template="base_config.toml")


def _validate_config(config: pydantic.BaseModel) -> Result[None]:
    # Both configuration loading and initialization use Config as their schema.
    assert isinstance(config, Config)
    return validate_declarations(config)


def initialize_settings() -> None:
    settings.initialize(
        name=ToolName("depmesh"),
        config_filename=settings.ConfigFilename("depmesh.toml"),
        config_validator=_validate_config,
    )


def main() -> None:
    initialize_settings()
    app()


@contextmanager
def _workspace_command_context(context: typer.Context) -> Iterator[PathInput]:
    with command_context(context) as command:
        cwd = PathInput(Path.cwd())
        context.with_resource(project_context(cwd=cwd, path=command.config_input)).unwrap()
        state = Storage()
        context.with_resource(storage.scope(state))
        context.call_on_close(state.close)
        config = load_project_config(Config).unwrap()
        context.with_resource(workspace.scope(construct_workspace(config)))
        context.with_resource(fileset_cache.scope(FilesetCache()))
        yield cwd


@app.command("dependencies")
def dependencies(
    context: typer.Context,
    artifacts: ArtifactsArgument,
    relation: RelationOption = None,
) -> None:
    with _workspace_command_context(context) as cwd:
        commands.dependencies(artifacts, relation or [], cwd=cwd).unwrap()


@filesets_app.command("list")
def list_filesets(context: typer.Context) -> None:
    """List configured fileset names and their property templates."""
    with _workspace_command_context(context):
        commands.list_filesets().unwrap()


@filesets_app.command("members")
def list_fileset_members(context: typer.Context, name: FilesetArgument) -> None:
    """List paths and resolved properties for one fileset. Runs any sources it uses."""
    with _workspace_command_context(context):
        commands.list_fileset_members(name).unwrap()


@filesets_app.command("inspect")
def inspect_filesets(context: typer.Context, artifacts: ArtifactsArgument) -> None:
    """Show memberships and resolved properties for artifact paths. May run every fileset command and Git source."""
    with _workspace_command_context(context) as cwd:
        commands.inspect_fileset_memberships(artifacts, cwd=cwd).unwrap()


@app.command("relations")
def relations(context: typer.Context) -> None:
    with _workspace_command_context(context):
        commands.relations().unwrap()


@tasks_app.command("scan")
def scan_tasks(
    context: typer.Context,
    policy: PolicyOption = None,
    relation: RelationOption = None,
) -> None:
    """Create or reuse tasks for the selected policies without running processors.

    Scan finds every related pair and queues a pending task for each new combination of file versions.
    Observed file changes invalidate stale tasks and retire their requests across all configured policies.
    Only selected policies get replacement tasks.
    Invalidated pending tasks leave the queue and can receive late results until deletion.
    After matching, the scan cleans up obsolete pending tasks across all configured policies.
    By default, it deletes tasks last updated more than one day ago, even if they just left the queue.
    By default, the scan includes every policy. Either relation ID selects the same policies.
    Configured filesets can add missing paths to discovery. They do not limit which pairs are refreshed.
    """
    with _workspace_command_context(context):
        commands.scan_tasks(policy_names=policy or (), relation_filters=relation or ()).unwrap()


@tasks_app.command("process")
def process_tasks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    artifacts: TaskArtifactsArgument = None,
    directory: DirectoryOption = None,
    fileset: FilesetOption = None,
    files_from: FilesFromOption = None,
    match: MatchOption = None,
    scan: ScanOption = False,
    policy: PolicyOption = None,
    relation: RelationOption = None,
    at_most: AtMostOption = None,
    max_dispatches: MaxDispatchesOption = None,
    launch_window: LaunchWindowOption = None,
    frontier: ProcessFrontierOption = False,
    jobs: JobsOption = None,
) -> None:
    """Advance current tasks until an action request, a work bound or an empty frontier.

    Use --scan to refresh all pairs first or omit it to resume from stored tasks.
    Each policy uses its configured fileset and matching mode by default.
    Use paths, --directory, --fileset or --files-from - to replace the files. Use --match to override the mode.
    After processing, the summary counts all matching current tasks, including those outside the work bounds.

    Constant processors assign a status without assessment.
    Command processors receive one batch as JSON Lines.
    The codex_cli processor starts a fresh ephemeral session per batch and needs an authenticated codex on PATH.
    Set an optional timeout per batch for command or codex_cli processors in depmesh.toml.
    See depmesh skill configuration for examples of a Python module and a two-stage review.

    Depmesh verifies both files before saving decisions from every automatic processor except the built-in constant.
    If files no longer match the scan, Depmesh skips affected decisions, saves the rest and stops with an error.
    Rescan before resuming.

    Processing has no work limit by default.
    To limit work, use any combination of --at-most, --max-dispatches, --launch-window and --frontier.
    Automatic cycles can run indefinitely without --max-dispatches or --launch-window.
    Use --jobs N to override the project's concurrency limit. Each completion can unlock new work on the frontier.
    On an action request or error, Depmesh starts no more batches and saves valid results from active batches.
    Follow the first request with depmesh complete-action-request ID STATUS to save the decision and continue.
    Repeating the same request reuses its ID. Changing processing options replaces the ID for that task.
    With no request, resume if the frontier size is positive.
    """
    with _workspace_command_context(context) as cwd:
        limits = ProcessingLimits(
            jobs=workspace.get().jobs if jobs is None else JobCount(jobs),
            at_most=TaskLimit(at_most) if at_most is not None else None,
            max_dispatches=DispatchCount(max_dispatches) if max_dispatches is not None else None,
            launch_window=launch_window,
            frontier=frontier,
        )
        selection = _task_selection(
            cwd=cwd,
            processing=True,
            artifacts=artifacts,
            directory=directory,
            fileset=fileset,
            files_from=files_from,
            match=match,
            all_tasks=False,
        ).unwrap()
        commands.process_tasks(
            scan=scan,
            limits=limits,
            selection=selection,
            policy_names=policy or (),
            relation_filters=relation or (),
        ).unwrap()


@app.command("complete-action-request")
def complete_action_request(
    context: typer.Context,
    action_request_id: ActionRequestIdArgument,
    status: StatusArgument,
    report: ReportOption = None,
    no_continue: NoContinueOption = False,
) -> None:
    """Save one allowed decision and continue processing with the original options.

    Use the same configuration file and cache. The request ID selects the task.
    Each continuation starts with fresh limits and repeats the scan if you used --scan.
    Follow any new request in the output. Use --no-continue to stop after saving the decision.
    """
    with _workspace_command_context(context):
        if status == PENDING and report:
            Err([cli_errors.InvalidArguments(reason="A pending task cannot have a report. Omit --report.")]).unwrap()
        commands.complete_action_request(
            action_request_id, TaskStatus(status), report=_report_value(report).unwrap(), no_continue=no_continue
        ).unwrap()


@tasks_app.command("summary")
def summarize_tasks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    artifacts: TaskArtifactsArgument = None,
    directory: DirectoryOption = None,
    fileset: FilesetOption = None,
    files_from: FilesFromOption = None,
    match: MatchOption = None,
    policy: PolicyOption = None,
    relation: RelationOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    task: TaskOption = None,
    older_than: OlderThanOption = None,
) -> None:
    """Count current tasks across scans by policy and status without changing the queue.

    Use the same filters as a query of current tasks.
    Each selected policy appears in the summary, even when no tasks match.
    Use --status pending to count all pending work, including tasks waiting on other policies.
    """
    with _workspace_command_context(context) as cwd:
        selection = _task_selection(
            cwd=cwd,
            artifacts=artifacts,
            directory=directory,
            fileset=fileset,
            files_from=files_from,
            match=match,
            all_tasks=False,
        ).unwrap()
        commands.summarize_tasks(
            cwd=cwd,
            selection=selection,
            policy_names=policy or (),
            relation_filters=relation or (),
            statuses=[TaskStatus(name) for name in status or ()],
            sources=source or (),
            targets=target or (),
            task_ids=task or (),
            older_than=older_than,
        ).unwrap()


@tasks_app.command("query")
def query_tasks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    artifacts: TaskArtifactsArgument = None,
    directory: DirectoryOption = None,
    fileset: FilesetOption = None,
    files_from: FilesFromOption = None,
    match: MatchOption = None,
    policy: PolicyOption = None,
    relation: RelationOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    task: TaskOption = None,
    older_than: OlderThanOption = None,
    outdated: OutdatedOption = False,
    frontier: FrontierOption = False,
    fields: FieldsOption = None,
    order_by: OrderByOption = None,
    limit: LimitOption = None,
) -> None:
    """Show current or obsolete tasks of configured policies without changing the queue.

    By default, show current tasks. Use --outdated to preview obsolete tasks before deletion.
    File states reflect the scan that matched each task. Combine filters to narrow the results.
    A query with no matches succeeds and prints nothing.
    Use --status pending --limit 10 for the first ten current pending tasks in queue order.
    Use --outdated --status pending to find IDs that can receive late results, oldest update first.
    Add --frontier for current tasks that can run first. Tasks in a cycle can run together.
    Use --order-by target --fields task_id,target for IDs and paths in target order.
    """
    with _workspace_command_context(context) as cwd:
        if outdated and frontier:
            Err([cli_errors.InvalidArguments(reason="--outdated and --frontier cannot be used together.")]).unwrap()
        selected_fields = _task_fields("--fields", fields).unwrap()
        ordering = _task_fields("--order-by", order_by).unwrap()
        scope = TaskQueryScope.current
        if outdated:
            scope = TaskQueryScope.obsolete
        elif frontier:
            scope = TaskQueryScope.frontier
        selection = _task_selection(
            cwd=cwd,
            artifacts=artifacts,
            directory=directory,
            fileset=fileset,
            files_from=files_from,
            match=match,
            all_tasks=False,
        ).unwrap()
        commands.query_tasks(
            cwd=cwd,
            selection=selection,
            policy_names=policy or (),
            relation_filters=relation or (),
            statuses=[TaskStatus(name) for name in status or ()],
            sources=source or (),
            targets=target or (),
            task_ids=task or (),
            older_than=older_than,
            scope=scope,
            fields=selected_fields,
            order_by=ordering,
            limit=TaskLimit(limit) if limit is not None else None,
        ).unwrap()


def _task_fields(option: str, values: list[str] | None) -> Result[tuple[TaskField, ...] | None]:
    """Parse one ordered list of distinct field names before consuming selection input."""
    if not values:
        return Ok(None)
    if len(values) != 1:
        return Err([cli_errors.InvalidArguments(reason=f"Use {option} once with a comma-separated list of fields.")])
    fields: list[TaskField] = []
    for item in values[0].split(","):
        name = item.strip()
        if not name:
            reason = f"Empty field name in {option}. Use one comma-separated list such as task_id,target."
            return Err([cli_errors.InvalidArguments(reason=reason)])
        try:
            field = TaskField(name)
        except ValueError:
            reason = f"Unknown field {name!r} in {option}. Choose from {', '.join(TaskField)}."
            return Err([cli_errors.InvalidArguments(reason=reason)])
        if field in fields:
            return Err([cli_errors.InvalidArguments(reason=f"Duplicate field {name!r} in {option}.")])
        fields.append(field)
    return Ok(tuple(fields))


@tasks_app.command("mark")
def mark_tasks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    new_status: StatusArgument,
    artifacts: TaskArtifactsArgument = None,
    directory: DirectoryOption = None,
    fileset: FilesetOption = None,
    files_from: FilesFromOption = None,
    match: MatchOption = None,
    policy: PolicyOption = None,
    relation: RelationOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    task: TaskOption = None,
    older_than: OlderThanOption = None,
    all_tasks: AllTasksOption = False,
    if_current: IfCurrentOption = False,
    report: ReportOption = None,
) -> None:
    """Save a result or requeue current tasks without scanning files.

    Supply a filter or --all. Preview current matches with tasks query using the same filters.
    Every matching policy must allow the new STATUS. --status filters by the previous status.
    Use pending to withdraw a result and its report.
    Only current tasks can be requeued. Use --task ID to give an obsolete pending task a late result.
    Preview these tasks with tasks query --outdated --status pending. They stay obsolete after marking.
    Add --if-current --status pending to update only the IDs that are still current and pending.
    All changes succeed or fail together.
    """
    with _workspace_command_context(context) as cwd:
        if if_current and not task:
            Err([cli_errors.InvalidArguments(reason="--if-current requires at least one --task ID.")]).unwrap()
        if new_status == PENDING and report:
            Err([cli_errors.InvalidArguments(reason="A pending task cannot have a report. Omit --report.")]).unwrap()
        if files_from and report and "-" in report:
            reason = "--report - and --files-from - cannot both read standard input."
            Err([cli_errors.InvalidArguments(reason=reason)]).unwrap()

        selection = _task_selection(
            cwd=cwd,
            artifacts=artifacts,
            directory=directory,
            fileset=fileset,
            files_from=files_from,
            match=match,
            all_tasks=all_tasks,
        ).unwrap()
        if not any((selection is not None, policy, relation, status, source, target, task, older_than, all_tasks)):
            Err([cli_errors.InvalidArguments(reason="tasks mark requires a task filter or --all.")]).unwrap()

        commands.mark_tasks(
            TaskStatus(new_status),
            cwd=cwd,
            report=_report_value(report).unwrap(),
            if_current=if_current,
            selection=selection,
            policy_names=policy or (),
            relation_filters=relation or (),
            statuses=[TaskStatus(name) for name in status or ()],
            sources=source or (),
            targets=target or (),
            task_ids=task or (),
            older_than=older_than,
        ).unwrap()


@tasks_app.command("delete")
def delete_tasks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    artifacts: TaskArtifactsArgument = None,
    directory: DirectoryOption = None,
    fileset: FilesetOption = None,
    files_from: FilesFromOption = None,
    match: MatchOption = None,
    policy: PolicyOption = None,
    relation: RelationOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    task: TaskOption = None,
    older_than: OlderThanOption = None,
    all_tasks: AllTasksOption = False,
    outdated: OutdatedOption = False,
    unconfigured: UnconfiguredOption = False,
) -> None:
    """Permanently delete tasks and their reports without confirmation.

    For configured policies, preview with tasks query using the same filters, omitting --all.
    Repeat --task to delete just the IDs you reviewed. IDs outside the selection are skipped.
    Use --all for all current tasks of configured policies or --outdated for all their obsolete tasks,
    including those still awaiting a result. Deleted IDs cannot receive late results.
    Use --unconfigured without filters to delete all tasks of absent policies, even temporarily removed ones.
    These tasks are hidden from tasks query.
    If no policies are configured, --unconfigured deletes every task in the project's cache.
    """
    with _workspace_command_context(context) as cwd:
        selected = any((policy, relation, status, source, target, task, older_than, all_tasks, outdated))
        if unconfigured:
            if selected or any((artifacts, directory, fileset, files_from, match)):
                reason = "Use --unconfigured alone, without task filters or --all."
                Err([cli_errors.InvalidArguments(reason=reason)]).unwrap()
            commands.delete_unconfigured_tasks().unwrap()
            return

        selection = _task_selection(
            cwd=cwd,
            artifacts=artifacts,
            directory=directory,
            fileset=fileset,
            files_from=files_from,
            match=match,
            all_tasks=all_tasks,
        ).unwrap()
        if not selected and selection is None:
            reason = "tasks delete requires a task filter, --all or --unconfigured."
            Err([cli_errors.InvalidArguments(reason=reason)]).unwrap()
        commands.delete_tasks(
            cwd=cwd,
            selection=selection,
            policy_names=policy or (),
            relation_filters=relation or (),
            statuses=[TaskStatus(name) for name in status or ()],
            sources=source or (),
            targets=target or (),
            task_ids=task or (),
            older_than=older_than,
            obsolete=outdated,
        ).unwrap()


def _task_selection(  # noqa: CFQ002 - Check mutually exclusive Typer arguments before reading any input.
    *,
    cwd: PathInput,
    artifacts: list[ArtifactId] | None,
    directory: list[ArtifactId] | None,
    fileset: list[FilesetName] | None,
    files_from: list[str] | None,
    match: list[EndpointMatch] | None,
    all_tasks: bool,
    processing: bool = False,
) -> Result[TaskSelection | None]:
    """Choose one file selection, rejecting conflicting options before reading standard input."""
    sources = bool(artifacts) + len(directory or ()) + len(fileset or ()) + len(files_from or ())
    if all_tasks and (sources or match):
        return Err([cli_errors.InvalidArguments(reason="Use --all without a direct file selection or --match.")])
    if sources > 1:
        reason = "Use only one of artifact paths, --directory, --fileset or --files-from -."
        return Err([cli_errors.InvalidArguments(reason=reason)])
    if match and len(match) > 1:
        return Err([cli_errors.InvalidArguments(reason="Supply --match at most once.")])
    mode = match[0] if match else None
    if not sources:
        if mode is None:
            return Ok(None)
        if not processing:
            reason = "--match requires artifact paths, --directory, --fileset or --files-from -."
            return Err([cli_errors.InvalidArguments(reason=reason)])
        return Ok(TaskSelection(files=None, match=mode))
    if artifacts:
        return commands.normalize_task_artifacts(artifacts, match=mode, cwd=cwd)
    if directory:
        return commands.normalize_task_directory(directory[0], match=mode, cwd=cwd)
    if fileset:
        return Ok(TaskSelection(files=fileset[0], match=mode))
    if files_from != ["-"]:
        return Err([cli_errors.InvalidArguments(reason="Use --files-from - to read paths from standard input.")])
    paths = _read_file_list()
    if paths.is_err():
        return Err(paths.unwrap_err())
    return Ok(TaskSelection(files=paths.unwrap(), match=mode))


def _read_file_list() -> Result[frozenset[ProjectPathId]]:
    """Read the same byte stream accepted from a configured fileset command."""
    if sys.stdin is None:
        return Err([FileListReadFailed(reason="standard input is unavailable")])
    try:
        data = sys.stdin.buffer.read()
    except (OSError, ValueError) as error:
        return Err([FileListReadFailed(reason=str(error)).with_cause(error)])
    with error_scope("--files-from -", environment=True):
        return parse_selected_paths(data)


def _report_value(report: list[str] | None) -> Result[TaskReport | None]:
    """Use the last occurrence after checking for conflicting input sources."""
    if not report:
        return Ok(None)
    value = report[-1]
    return _read_report() if value == "-" else Ok(TaskReport(value))


def _read_report() -> Result[TaskReport]:
    """Read the whole report without translating line endings or stripping whitespace."""
    if sys.stdin is None:
        return Err([ReportReadFailed(reason="standard input is unavailable")])
    try:
        return Ok(TaskReport(sys.stdin.buffer.read().decode("utf-8")))
    except (OSError, ValueError) as error:
        return Err([ReportReadFailed(reason=str(error)).with_cause(error)])
