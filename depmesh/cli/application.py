from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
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
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.output import StreamOutputEmitter, output
from llm_tool_cli.paths import PathInput, ProjectPathId

from depmesh.cli.entities import (
    ActionRequestIdArgument,
    AllowLateOption,
    AllPoliciesOption,
    ArtifactsArgument,
    FieldsOption,
    FilesetExpressionArgument,
    FilesetOption,
    FrontierOption,
    JobsOption,
    LimitOption,
    MatchOption,
    MaxDispatchesOption,
    NoContinueOption,
    ObsoleteOption,
    OlderThanOption,
    OptionalPoliciesArgument,
    OrderByOption,
    PoliciesArgument,
    RelationOption,
    ReportOption,
    ScanOption,
    SoftStopAfterOption,
    SourceOption,
    StatusArgument,
    StatusOption,
    TargetOption,
    TaskOption,
)
from depmesh.cli.errors import FileListReadFailed, ReportReadFailed
from depmesh.domain.entities import ArtifactId
from depmesh.filesets import FilesetCache, fileset_cache, parse_selected_paths
from depmesh.policies.entities import (
    PENDING,
    DispatchCount,
    EndpointMatch,
    FilesetExpression,
    JobCount,
    PolicyName,
    ProcessingLimits,
    TaskField,
    TaskFilters,
    TaskId,
    TaskLimit,
    TaskQueryScope,
    TaskReport,
    TaskSelection,
    TaskStatus,
)
from depmesh.protocol import SkillDocument
from depmesh.runtime import commands
from depmesh.storage import Storage, storage
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace

app = create_app(help="Discover dependencies and process tasks for related files.")
filesets_app = typer.Typer(
    help="List filesets, enumerate members and inspect artifact memberships.", no_args_is_help=True
)
app.add_typer(filesets_app, name="filesets")
tasks_app = typer.Typer(
    help=(
        "Manage tasks in the project cache. Use depmesh policies to inspect policies and tasks summary for counts.\n\n"
        "Only one command can write to a project's database at a time. "
        "Use tasks query or tasks summary to check progress while processors run."
    ),
    no_args_is_help=True,
)
app.add_typer(tasks_app, name="tasks")
cache_app = typer.Typer(help="Manage the selected Depmesh cache.", no_args_is_help=True)
app.add_typer(cache_app, name="cache")
register_cache_clean_command(
    cache_app,
    help=(
        "Delete the current project's cache without confirmation, including pending tasks and retained results. "
        "Use --global for shared data only or --all for shared data and every project.\n\n"
        "Wait for commands using the affected caches to finish. Cleanup does not wait for them."
    ),
)
register_skill_command(app, package="depmesh.skills", documents=SkillDocument)
register_version_command(app, distribution="depmesh")
register_init_command(
    app,
    config_class=Config,
    package="depmesh.workspace",
    template="base_config.toml",
    help="Create a starter configuration without overwriting an existing file.",
)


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
def _workspace_command_context(context: typer.Context, *, writing: bool = False) -> Iterator[PathInput]:
    with command_context(context) as command:
        cwd = PathInput(Path.cwd())
        context.with_resource(project_context(cwd=cwd, path=command.config_input)).unwrap()
        state = Storage(writing=writing)
        context.with_resource(storage.scope(state))
        context.call_on_close(state.close)
        config = load_project_config(Config).unwrap()
        emitter = StreamOutputEmitter(journal_processor=config.journal.processor())
        context.with_resource(output.scope(emitter))
        context.with_resource(workspace.scope(construct_workspace(config)))
        context.with_resource(fileset_cache.scope(FilesetCache()))
        yield cwd


@app.command("dependencies")
def dependencies(
    context: typer.Context,
    artifacts: ArtifactsArgument,
    relation: RelationOption = None,
) -> None:
    """Find dependencies of one or more artifacts in the selected relation directions.

    Use paths relative to the current directory or start with @/ for the project root.
    Run depmesh relations to list IDs. Omit -r to query both directions of every relation.
    Results merge across artifacts. Query each path separately to see its dependencies.
    """
    with _workspace_command_context(context) as cwd:
        commands.dependencies(artifacts, relation or [], cwd=cwd).unwrap()


@filesets_app.command("list")
def list_filesets(context: typer.Context) -> None:
    """List configured fileset names and their property templates."""
    with _workspace_command_context(context):
        commands.list_filesets().unwrap()


@filesets_app.command("members")
def list_fileset_members(context: typer.Context, expression: FilesetExpressionArgument) -> None:
    """Preview paths selected by a fileset name or expression. Runs the sources it uses.

    Use a name from filesets list to include its resolved properties.
    Quote expressions as in depmesh filesets members 'changes & @/src/**'.
    Expressions follow the same rules as --fileset EXPR on task commands.
    """
    with _workspace_command_context(context):
        commands.list_fileset_members(FilesetExpression(expression)).unwrap()


@filesets_app.command("inspect")
def inspect_filesets(context: typer.Context, artifacts: ArtifactsArgument) -> None:
    """Show memberships and resolved properties for artifact paths. May run every fileset command and Git source.

    Use paths relative to the current directory or start with @/ for the project root.
    """
    with _workspace_command_context(context) as cwd:
        commands.inspect_fileset_memberships(artifacts, cwd=cwd).unwrap()


@app.command("relations")
def relations(context: typer.Context) -> None:
    """Pair each canonical relation ID with its reverse ID and show both descriptions."""
    with _workspace_command_context(context):
        commands.relations().unwrap()


@app.command("policies")
def list_policies(context: typer.Context, policies: OptionalPoliciesArgument = None) -> None:
    """Show configured policies and their processor transitions.

    Omit names to list every policy in declaration order. Use depmesh policies review audit to select two.
    This reads the configuration without evaluating filesets, running processors or opening the task database.
    If depmesh policies succeeds and prints nothing, no policies are configured.
    """
    with _workspace_command_context(context):
        commands.list_policies(policy_names=policies or ()).unwrap()


@tasks_app.command("scan")
def scan_tasks(
    context: typer.Context,
    policies: OptionalPoliciesArgument = None,
    all_policies: AllPoliciesOption = False,
) -> None:
    """Create or reuse tasks for the selected policies without running processors.

    Name one or more policies or use --all to scan every configured policy.
    Scan finds every related pair and queues a pending task for each new combination of file versions.
    Observed file changes invalidate stale tasks and retire their requests across all configured policies.
    Only selected policies get replacement tasks.
    Invalidated pending tasks leave the queue and can receive late results until deletion.
    After matching, the scan cleans up obsolete pending tasks across all configured policies.
    By default, it deletes tasks last updated more than one day ago, even if they just left the queue.
    Configured filesets can add missing paths to discovery. They do not limit which pairs are refreshed.
    """
    with _workspace_command_context(context, writing=True):
        if bool(policies) == all_policies:
            reason = "For tasks scan, supply policy names or --all, but not both."
            Err([cli_errors.InvalidArguments(reason=reason)]).unwrap()
        commands.scan_tasks(policy_names=policies or ()).unwrap()


@tasks_app.command("process")
def process_tasks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    policies: PoliciesArgument,
    fileset: FilesetOption = None,
    scan: ScanOption = False,
    max_dispatches: MaxDispatchesOption = None,
    soft_stop_after: SoftStopAfterOption = None,
    jobs: JobsOption = None,
) -> None:
    """Advance current tasks until an action request, a work bound or an empty frontier.

    Name one or more policies, as in depmesh tasks process review audit.
    Resume stored tasks or use --scan to refresh all pairs first.
    Journal lines show progress before the final results. Set journal.cmd in depmesh.toml to forward them.
    Use --fileset to replace each policy's configured fileset and keep its matching mode.
    Processing has no work limit by default. Automatic cycles can run indefinitely.
    Use --max-dispatches, --soft-stop-after or both to limit work.
    Processors can run tasks query and tasks summary. Other writers for this database fail with lock_timeout.
    Follow any action request. Otherwise, resume if the frontier size is positive.
    See depmesh skill usage for details and depmesh policies for processor transitions.
    """
    with _workspace_command_context(context, writing=True):
        job_count = _single_option("--jobs", jobs).unwrap()
        dispatch_limit = _single_option("--max-dispatches", max_dispatches).unwrap()
        limits = ProcessingLimits(
            jobs=workspace.get().jobs if job_count is None else JobCount(job_count),
            max_dispatches=DispatchCount(dispatch_limit) if dispatch_limit is not None else None,
            soft_stop_after=_single_option("--soft-stop-after", soft_stop_after).unwrap(),
        )
        selection = _task_selection(policies=policies, fileset=fileset, match=None).unwrap()
        commands.process_tasks(
            scan=scan,
            limits=limits,
            files=selection.files if selection is not None else None,
            policy_names=policies,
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
    A journal entry confirms the saved decision before processing resumes.
    Each continuation starts with fresh limits and repeats the scan if you used --scan.
    Follow any new request in the output. Use --no-continue to stop after saving the decision.
    """
    with _workspace_command_context(context, writing=True):
        _validate_report(report, status=status).unwrap()
        commands.complete_action_request(
            action_request_id, TaskStatus(status), report=_report_value(report).unwrap(), no_continue=no_continue
        ).unwrap()


@tasks_app.command("summary")
def summarize_tasks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    policies: OptionalPoliciesArgument = None,
    fileset: FilesetOption = None,
    match: MatchOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    task: TaskOption = None,
    older_than: OlderThanOption = None,
) -> None:
    """Count current tasks across scans by policy and status without changing the queue.

    Omit policy names to include every configured policy.
    Use the same filters as a query of current tasks. Configured filesets do not restrict the counts.
    Each selected policy appears in the summary, even when no tasks match.
    Use --status pending to count all pending work, including tasks waiting on other policies.
    """
    with _workspace_command_context(context) as cwd:
        filters = _task_filters(cwd, source, target, status, task, older_than).unwrap()
        selection = _task_selection(policies=policies, fileset=fileset, match=match).unwrap()
        commands.summarize_tasks(
            filters=filters,
            selection=selection,
            policy_names=policies or (),
        ).unwrap()


@tasks_app.command("query")
def query_tasks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    policies: OptionalPoliciesArgument = None,
    fileset: FilesetOption = None,
    match: MatchOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    task: TaskOption = None,
    older_than: OlderThanOption = None,
    obsolete: ObsoleteOption = False,
    frontier: FrontierOption = False,
    fields: FieldsOption = None,
    order_by: OrderByOption = None,
    limit: LimitOption = None,
) -> None:
    """Show current or obsolete tasks of configured policies without changing the queue.

    Omit policy names to include every configured policy. Configured filesets do not restrict the results.
    By default, show current tasks. Use --obsolete to preview obsolete tasks before deletion.
    File states reflect the scan that matched each task. Combine filters to narrow the results.
    A query with no matches succeeds and prints nothing.
    Use --status pending --limit 10 for the first ten current pending tasks in queue order.
    Use --obsolete --status pending to find IDs that can receive late results, oldest update first.
    With --frontier, your filters decide which current tasks count as unresolved.
    Processing uses each policy's fileset and accepted processor inputs, so its frontier can differ.
    Use --order-by target --fields task_id,target for IDs and paths in target order.
    """
    with _workspace_command_context(context) as cwd:
        if obsolete and frontier:
            Err([cli_errors.InvalidArguments(reason="--obsolete and --frontier cannot be used together.")]).unwrap()
        selected_fields = _task_fields("--fields", fields).unwrap()
        ordering = _task_fields("--order-by", order_by).unwrap()
        filters = _task_filters(cwd, source, target, status, task, older_than).unwrap()
        task_limit = _single_option("--limit", limit).unwrap()
        scope = TaskQueryScope.current
        if obsolete:
            scope = TaskQueryScope.obsolete
        elif frontier:
            scope = TaskQueryScope.frontier
        selection = _task_selection(policies=policies, fileset=fileset, match=match).unwrap()
        commands.query_tasks(
            filters=filters,
            selection=selection,
            policy_names=policies or (),
            scope=scope,
            fields=selected_fields,
            order_by=ordering,
            limit=TaskLimit(task_limit) if task_limit is not None else None,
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
    policies: OptionalPoliciesArgument = None,
    fileset: FilesetOption = None,
    match: MatchOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    task: TaskOption = None,
    older_than: OlderThanOption = None,
    all_policies: AllPoliciesOption = False,
    allow_late: AllowLateOption = False,
    report: ReportOption = None,
) -> None:
    """Save a result or requeue current tasks without scanning files.

    Name policies, supply --task IDs or use --all for every configured policy.
    Use --all without policy names or IDs. Other filters still apply.
    Preview current matches with tasks query using the same policies and filters, omitting --all.
    Configured filesets do not restrict the update. Run tasks scan POLICY... first to detect file changes.
    Every matching policy must allow the new STATUS. --status filters by the previous status.
    Use pending to withdraw a result and its report.
    By default, skip IDs outside the current selection. Add --status pending to protect existing results.
    Use --task ID --allow-late to give an obsolete pending task a late result.
    Preview these tasks with tasks query --obsolete --status pending. They stay obsolete after marking.
    All changes succeed or fail together.
    """
    with _workspace_command_context(context, writing=True) as cwd:
        _validate_update_scope(policies=policies, task_ids=task, all_policies=all_policies).unwrap()
        if allow_late and (not task or new_status == PENDING):
            reason = "--allow-late requires a --task ID and a new status other than pending."
            Err([cli_errors.InvalidArguments(reason=reason)]).unwrap()
        _validate_report(report, status=new_status).unwrap()
        filters = _task_filters(cwd, source, target, status, task, older_than).unwrap()
        selection = _task_selection(
            policies=policies, fileset=fileset, match=match, report_from_stdin=report == ["-"]
        ).unwrap()
        commands.mark_tasks(
            TaskStatus(new_status),
            filters=filters,
            report=_report_value(report).unwrap(),
            allow_late=allow_late,
            selection=selection,
            policy_names=policies or (),
        ).unwrap()


@tasks_app.command("delete")
def delete_tasks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    policies: OptionalPoliciesArgument = None,
    fileset: FilesetOption = None,
    match: MatchOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    task: TaskOption = None,
    older_than: OlderThanOption = None,
    all_policies: AllPoliciesOption = False,
    obsolete: ObsoleteOption = False,
) -> None:
    """Permanently delete tasks and their reports without confirmation.

    Name policies, supply --task IDs or use --all for every configured policy.
    Use --all without policy names or IDs. Other filters still apply.
    Preview with tasks query using the same policies and filters, omitting --all.
    Configured filesets do not restrict deletion.
    Repeat --task to delete just the IDs you reviewed. IDs outside the selection are skipped.
    Use --all --obsolete to delete all visible obsolete tasks, including those still awaiting a result.
    Deleted IDs cannot receive late results.
    For policies absent from the configuration, see tasks delete-unconfigured.
    """
    with _workspace_command_context(context, writing=True) as cwd:
        _validate_update_scope(policies=policies, task_ids=task, all_policies=all_policies).unwrap()
        filters = _task_filters(cwd, source, target, status, task, older_than).unwrap()
        selection = _task_selection(policies=policies, fileset=fileset, match=match).unwrap()
        commands.delete_tasks(
            filters=filters,
            selection=selection,
            policy_names=policies or (),
            obsolete=obsolete,
        ).unwrap()


@tasks_app.command("delete-unconfigured")
def delete_unconfigured_tasks(context: typer.Context) -> None:
    """Permanently delete all tasks of absent policies without confirmation.

    This includes pending work and all results, even for temporarily removed policies.
    These tasks are hidden from tasks query. Check the active policies with depmesh policies first.
    If no policies are configured, this deletes every task in the project's cache.
    """
    with _workspace_command_context(context, writing=True):
        commands.delete_unconfigured_tasks().unwrap()


def _single_option[T](option: str, values: list[T] | None) -> Result[T | None]:
    """Keep all occurrences during parsing so a later value cannot silently replace an earlier one."""
    if not values:
        return Ok(None)
    if len(values) > 1:
        return Err([cli_errors.InvalidArguments(reason=f"Supply {option} at most once.")])
    return Ok(values[0])


def _validate_update_scope(
    *, policies: list[PolicyName] | None, task_ids: list[TaskId] | None, all_policies: bool
) -> Result[None]:
    """Require an explicit scope before using filters to narrow a mark or deletion."""
    if all_policies and (policies or task_ids):
        return Err([cli_errors.InvalidArguments(reason="Use --all without policy names or --task.")])
    if not (policies or task_ids or all_policies):
        reason = "Supply policy names, --task IDs or --all for every configured policy."
        return Err([cli_errors.InvalidArguments(reason=reason)])
    return Ok(None)


@unwrap_to_error
def _task_filters(
    cwd: PathInput,
    sources: list[ArtifactId] | None,
    targets: list[ArtifactId] | None,
    statuses: list[str] | None,
    task_ids: list[TaskId] | None,
    older_than: list[timedelta] | None,
) -> Result[TaskFilters]:
    """Normalize the shared filters before a path list or report can consume stdin."""
    return commands.normalize_task_filters(
        cwd=cwd,
        sources=sources or (),
        targets=targets or (),
        statuses=[TaskStatus(name) for name in statuses or ()],
        task_ids=task_ids or (),
        older_than=_single_option("--older-than", older_than).unwrap(),
    )


@unwrap_to_error
def _task_selection(
    *,
    policies: list[PolicyName] | None,
    fileset: list[str] | None,
    match: list[EndpointMatch] | None,
    report_from_stdin: bool = False,
) -> Result[TaskSelection | None]:
    """Validate the selection before either paths or a report can consume standard input."""
    expression = _single_option("--fileset", fileset).unwrap()
    mode = _single_option("--match", match).unwrap()
    if mode is not None and expression is None:
        return Err([cli_errors.InvalidArguments(reason="--match requires --fileset.")])
    if expression == "-" and report_from_stdin:
        reason = "--report - and --fileset - cannot both read standard input."
        return Err([cli_errors.InvalidArguments(reason=reason)])
    if policies and (expression == "-" or report_from_stdin):
        workspace.get().select_policies(policy_names=policies).unwrap()
    if expression is None:
        return Ok(None)
    if expression == "-":
        return Ok(TaskSelection(files=_read_file_list().unwrap(), match=mode))
    files = FilesetExpression(expression)
    if report_from_stdin:
        with error_scope("--fileset", environment=True):
            workspace.get().parse_fileset_expression(files).unwrap()
    return Ok(TaskSelection(files=files, match=mode))


def _read_file_list() -> Result[frozenset[ProjectPathId]]:
    """Read the same byte stream accepted from a configured fileset command."""
    if sys.stdin is None:
        return Err([FileListReadFailed(reason="standard input is unavailable")])
    try:
        data = sys.stdin.buffer.read()
    except (OSError, ValueError) as error:
        return Err([FileListReadFailed(reason=str(error)).with_cause(error)])
    with error_scope("--fileset -", environment=True):
        return parse_selected_paths(data)


def _validate_report(report: list[str] | None, *, status: str) -> Result[None]:
    """Reject invalid report options before either input can consume stdin."""
    if report and len(report) > 1:
        return Err([cli_errors.InvalidArguments(reason="Supply --report at most once.")])
    if report and status == PENDING:
        return Err([cli_errors.InvalidArguments(reason="A pending task cannot have a report. Omit --report.")])
    return Ok(None)


def _report_value(report: list[str] | None) -> Result[TaskReport | None]:
    """Read the validated report after checking for conflicting input sources."""
    if not report:
        return Ok(None)
    value = report[0]
    return _read_report() if value == "-" else Ok(TaskReport(value))


def _read_report() -> Result[TaskReport]:
    """Read the whole report without translating line endings or stripping whitespace."""
    if sys.stdin is None:
        return Err([ReportReadFailed(reason="standard input is unavailable")])
    try:
        return Ok(TaskReport(sys.stdin.buffer.read().decode("utf-8")))
    except (OSError, ValueError) as error:
        return Err([ReportReadFailed(reason=str(error)).with_cause(error)])
