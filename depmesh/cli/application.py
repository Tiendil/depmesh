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

from depmesh.checks import record_context
from depmesh.checks.entities import (
    PENDING,
    CheckContext,
    CheckReport,
    CheckStatus,
    DispatchCount,
    JobCount,
    PairSelectionPolicy,
    ProcessingLimits,
    RecordField,
    RecordId,
    RecordLimit,
    RecordQueryScope,
    RecordSelection,
)
from depmesh.cli.entities import (
    ActionRequestIdArgument,
    AllRecordsOption,
    ArtifactsArgument,
    AtMostOption,
    CheckContextArgument,
    CheckContextOption,
    CheckOption,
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
    ProcessAllOption,
    ProcessFrontierOption,
    RecordArtifactsArgument,
    RecordOption,
    RelationOption,
    ReportOption,
    ScanOption,
    SourceOption,
    StatusArgument,
    StatusOption,
    TargetOption,
    UnconfiguredOption,
)
from depmesh.cli.errors import FileListReadFailed, ReportReadFailed
from depmesh.domain.entities import ArtifactId, FilesetName
from depmesh.filesets import FilesetCache, fileset_cache, parse_selected_paths
from depmesh.protocol import SkillDocument
from depmesh.runtime import commands
from depmesh.storage import Storage, selected_cache, storage
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace

app = create_app(help="Inspect configured relations, dependencies, filesets, and checks.")
filesets_app = typer.Typer(
    help="List filesets, enumerate members and inspect artifact memberships.", no_args_is_help=True
)
app.add_typer(filesets_app, name="filesets")
checks_app = typer.Typer(help="Manage check records. Each command requires --context TEXT.", no_args_is_help=True)
app.add_typer(checks_app, name="checks")
context_app = typer.Typer(help="List or delete stored check contexts for this project.", no_args_is_help=True)
app.add_typer(context_app, name="context")
cache_app = typer.Typer(help="Manage the selected Depmesh cache.", no_args_is_help=True)
app.add_typer(cache_app, name="cache")
register_cache_clean_command(
    cache_app,
    cache_factory=lambda context: Ok(selected_cache()),
    help=(
        "Delete the current project's cache without confirmation, including pending checks and retained results "
        "in every context. "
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
def _project_command_context(context: typer.Context) -> Iterator[PathInput]:
    with command_context(context) as command:
        cwd = PathInput(Path.cwd())
        context.with_resource(project_context(cwd=cwd, path=command.config_input)).unwrap()
        state = Storage()
        context.with_resource(storage.scope(state))
        context.call_on_close(state.close)
        yield cwd


@contextmanager
def _workspace_command_context(context: typer.Context) -> Iterator[PathInput]:
    with _project_command_context(context) as cwd:
        config = load_project_config(Config).unwrap()
        context.with_resource(workspace.scope(construct_workspace(config)))
        context.with_resource(fileset_cache.scope(FilesetCache()))
        yield cwd


@contextmanager
def _check_command_context(context: typer.Context, values: list[str]) -> Iterator[PathInput]:
    with _workspace_command_context(context) as cwd:
        if len(values) != 1 or not values[0]:
            reason = "Supply --context exactly once with a nonempty value."
            Err([cli_errors.InvalidArguments(reason=reason)]).unwrap()
        context.with_resource(record_context.scope(CheckContext(values[0])))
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


@context_app.command("list")
def list_contexts(context: typer.Context) -> None:
    """List check contexts with stored records and count what deleting each would remove.

    Counts include obsolete records and records of checks absent from the configuration.
    Contexts with no records are omitted.
    """
    with _project_command_context(context):
        commands.list_check_contexts().unwrap()


@context_app.command("delete")
def delete_context(context: typer.Context, name: CheckContextArgument) -> None:
    """Permanently delete all records and reports in one context without confirmation.

    This includes pending work, obsolete records and records of checks absent from the configuration.
    Use context list to preview counts. Pass the exact name, including case and surrounding spaces.
    For a name starting with a dash, use context delete -- -draft. An unknown name removes zero records.
    """
    with _project_command_context(context):
        if not name:
            Err([cli_errors.InvalidArguments(reason="Supply a nonempty context name.")]).unwrap()
        context.with_resource(record_context.scope(CheckContext(name)))
        commands.delete_check_context().unwrap()


@checks_app.command("scan")
def scan_checks(
    context: typer.Context,
    check_context: CheckContextOption,
    check: CheckOption = None,
    relation: RelationOption = None,
) -> None:
    """Update all pairs of the selected checks without running checkers.

    Scan evaluates the required filesets and queues new file versions as pending.
    Invalidated pending records leave the queue and can receive late results until deletion.
    After matching, the scan cleans up obsolete pending records across all configured checks.
    By default, it deletes records last updated more than one day ago, even if they just left the queue.
    Each context has its own queue. Scans only invalidate and clean up records in the selected context.
    Include every check by default. Either relation ID selects the same checks.
    Configured filesets can add missing paths to discovery. They do not limit which pairs are refreshed.
    """
    with _check_command_context(context, check_context):
        commands.scan_checks(check_names=check or (), relation_filters=relation or ()).unwrap()


@checks_app.command("process")
def process_checks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    check_context: CheckContextOption,
    artifacts: RecordArtifactsArgument = None,
    directory: DirectoryOption = None,
    fileset: FilesetOption = None,
    files_from: FilesFromOption = None,
    match: MatchOption = None,
    scan: ScanOption = False,
    check: CheckOption = None,
    relation: RelationOption = None,
    at_most: AtMostOption = None,
    max_dispatches: MaxDispatchesOption = None,
    launch_window: LaunchWindowOption = None,
    frontier: ProcessFrontierOption = False,
    process_all: ProcessAllOption = False,
    jobs: JobsOption = 1,
) -> None:
    """Advance current records until an action request, a work bound or an empty frontier.

    Use --scan to refresh all pairs first or omit it to resume from stored records.
    Each check uses its configured fileset and matching policy by default.
    Supply paths, --directory, --fileset or --files-from - to replace the files, or --match to override the policy.
    After processing, the summary counts all matching current records, including those outside the work bounds.

    Constant processors assign a status without assessment.
    Command processors receive one batch as JSON Lines.
    The codex_cli processor starts a fresh ephemeral session per batch and needs an authenticated codex on PATH.
    Set an optional timeout per batch for command or codex_cli processors in depmesh.toml.
    See depmesh skill configuration for examples of a Python module and a two-stage review.

    Depmesh verifies both files before saving decisions from every automatic processor except the built-in constant.
    If files no longer match the scan, Depmesh skips affected decisions, saves the rest and stops with an error.
    Rescan in the same context before resuming.

    Combine --at-most, --max-dispatches, --launch-window and --frontier, or use --all alone for the work bound.
    Use --jobs N to run up to N batches at once. Each completion can unlock new work on the frontier.
    Use --max-dispatches or --launch-window to bound automatic cycles.
    On an action request or error, Depmesh starts no more batches and saves valid results from active batches.
    Follow the first request with depmesh complete-action-request ID STATUS to save the decision and continue.
    Repeating the same request reuses its ID. Changing processing options replaces the ID for that record.
    With no request, resume if the frontier size is positive.
    """
    with _check_command_context(context, check_context) as cwd:
        bounded = at_most is not None or max_dispatches is not None or launch_window is not None or frontier
        if not bounded and not process_all:
            reason = "checks process requires --at-most, --max-dispatches, --launch-window, --frontier or --all."
            Err([cli_errors.InvalidArguments(reason=reason)]).unwrap()
        if bounded and process_all:
            reason = "Use --all without --at-most, --max-dispatches, --launch-window or --frontier."
            Err([cli_errors.InvalidArguments(reason=reason)]).unwrap()
        limits = ProcessingLimits(
            jobs=JobCount(jobs),
            at_most=RecordLimit(at_most) if at_most is not None else None,
            max_dispatches=DispatchCount(max_dispatches) if max_dispatches is not None else None,
            launch_window=launch_window,
            frontier=frontier,
        )
        selection = _record_selection(
            cwd=cwd,
            processing=True,
            artifacts=artifacts,
            directory=directory,
            fileset=fileset,
            files_from=files_from,
            match=match,
            all_records=False,
        ).unwrap()
        commands.process_checks(
            scan=scan,
            limits=limits,
            selection=selection,
            check_names=check or (),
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

    Use the same configuration file and cache. The request ID selects the record and context.
    Each continuation starts with fresh limits and repeats the scan if you used --scan.
    Follow any new request in the output. Use --no-continue to stop after saving the decision.
    """
    with _workspace_command_context(context):
        if status == PENDING and report:
            Err([cli_errors.InvalidArguments(reason="A pending record cannot have a report. Omit --report.")]).unwrap()
        commands.complete_action_request(
            action_request_id, CheckStatus(status), report=_report_value(report).unwrap(), no_continue=no_continue
        ).unwrap()


@checks_app.command("summary")
def summarize_checks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    check_context: CheckContextOption,
    artifacts: RecordArtifactsArgument = None,
    directory: DirectoryOption = None,
    fileset: FilesetOption = None,
    files_from: FilesFromOption = None,
    match: MatchOption = None,
    check: CheckOption = None,
    relation: RelationOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    record: RecordOption = None,
    older_than: OlderThanOption = None,
) -> None:
    """Count current records across scans by check and status without changing the queue.

    Use the same filters as a query of current records. Each check counts its own pairs.
    A check with zero pairs participated but had no matching records.
    Use --status pending to count all pending work, including records waiting on other checks.
    """
    with _check_command_context(context, check_context) as cwd:
        selection = _record_selection(
            cwd=cwd,
            artifacts=artifacts,
            directory=directory,
            fileset=fileset,
            files_from=files_from,
            match=match,
            all_records=False,
        ).unwrap()
        commands.summarize_checks(
            cwd=cwd,
            selection=selection,
            check_names=check or (),
            relation_filters=relation or (),
            statuses=[CheckStatus(name) for name in status or ()],
            sources=source or (),
            targets=target or (),
            record_ids=[RecordId(value) for value in record or ()],
            older_than=older_than,
        ).unwrap()


@checks_app.command("query")
def query_checks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    check_context: CheckContextOption,
    artifacts: RecordArtifactsArgument = None,
    directory: DirectoryOption = None,
    fileset: FilesetOption = None,
    files_from: FilesFromOption = None,
    match: MatchOption = None,
    check: CheckOption = None,
    relation: RelationOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    record: RecordOption = None,
    older_than: OlderThanOption = None,
    outdated: OutdatedOption = False,
    frontier: FrontierOption = False,
    fields: FieldsOption = None,
    order_by: OrderByOption = None,
    limit: LimitOption = None,
) -> None:
    """Show current or obsolete records of configured checks without changing the queue.

    By default, show current records. Use --outdated to preview obsolete records before deletion.
    File states reflect the scan that matched each record. Combine filters to narrow the results.
    A query with no matches succeeds and prints nothing.
    Use --status pending --limit 10 for the first ten current pending records in queue order.
    Use --outdated --status pending to find IDs that can receive late results, oldest update first.
    Add --frontier for current records that can run first. Records in a cycle can run together.
    Use --order-by target --fields record_id,target for IDs and paths in target order.
    """
    with _check_command_context(context, check_context) as cwd:
        if outdated and frontier:
            Err([cli_errors.InvalidArguments(reason="--outdated and --frontier cannot be used together.")]).unwrap()
        selected_fields = _record_fields("--fields", fields).unwrap()
        ordering = _record_fields("--order-by", order_by).unwrap()
        scope = RecordQueryScope.current
        if outdated:
            scope = RecordQueryScope.obsolete
        elif frontier:
            scope = RecordQueryScope.frontier
        selection = _record_selection(
            cwd=cwd,
            artifacts=artifacts,
            directory=directory,
            fileset=fileset,
            files_from=files_from,
            match=match,
            all_records=False,
        ).unwrap()
        commands.query_checks(
            cwd=cwd,
            selection=selection,
            check_names=check or (),
            relation_filters=relation or (),
            statuses=[CheckStatus(name) for name in status or ()],
            sources=source or (),
            targets=target or (),
            record_ids=[RecordId(value) for value in record or ()],
            older_than=older_than,
            scope=scope,
            fields=selected_fields,
            order_by=ordering,
            limit=RecordLimit(limit) if limit is not None else None,
        ).unwrap()


def _record_fields(option: str, values: list[str] | None) -> Result[tuple[RecordField, ...] | None]:
    """Parse one ordered list of distinct field names before consuming selection input."""
    if not values:
        return Ok(None)
    if len(values) != 1:
        return Err([cli_errors.InvalidArguments(reason=f"Use {option} once with a comma-separated list of fields.")])
    fields: list[RecordField] = []
    for item in values[0].split(","):
        name = item.strip()
        if not name:
            reason = f"Empty field name in {option}. Use one comma-separated list such as record_id,target."
            return Err([cli_errors.InvalidArguments(reason=reason)])
        try:
            field = RecordField(name)
        except ValueError:
            reason = f"Unknown field {name!r} in {option}. Choose from {', '.join(RecordField)}."
            return Err([cli_errors.InvalidArguments(reason=reason)])
        if field in fields:
            return Err([cli_errors.InvalidArguments(reason=f"Duplicate field {name!r} in {option}.")])
        fields.append(field)
    return Ok(tuple(fields))


@checks_app.command("mark")
def mark_checks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    new_status: StatusArgument,
    check_context: CheckContextOption,
    artifacts: RecordArtifactsArgument = None,
    directory: DirectoryOption = None,
    fileset: FilesetOption = None,
    files_from: FilesFromOption = None,
    match: MatchOption = None,
    check: CheckOption = None,
    relation: RelationOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    record: RecordOption = None,
    older_than: OlderThanOption = None,
    all_records: AllRecordsOption = False,
    if_current: IfCurrentOption = False,
    report: ReportOption = None,
) -> None:
    """Record a result or requeue current records without scanning files.

    Supply a filter or --all. Preview current matches with checks query in the same context and with the same filters.
    Every matching check must allow the new STATUS. --status filters by the previous status.
    Use pending to withdraw a result and its report.
    Only current records can be requeued. Use --record ID to give an obsolete pending record a late result.
    Preview these records with checks query --outdated --status pending. They stay obsolete after marking.
    Add --if-current --status pending to update only the IDs that are still current and pending.
    All changes succeed or fail together.
    """
    with _check_command_context(context, check_context) as cwd:
        if if_current and not record:
            Err([cli_errors.InvalidArguments(reason="--if-current requires at least one --record ID.")]).unwrap()
        if new_status == PENDING and report:
            Err([cli_errors.InvalidArguments(reason="A pending record cannot have a report. Omit --report.")]).unwrap()
        if files_from and report and "-" in report:
            reason = "--report - and --files-from - cannot both read standard input."
            Err([cli_errors.InvalidArguments(reason=reason)]).unwrap()

        selection = _record_selection(
            cwd=cwd,
            artifacts=artifacts,
            directory=directory,
            fileset=fileset,
            files_from=files_from,
            match=match,
            all_records=all_records,
        ).unwrap()
        if not any((selection is not None, check, relation, status, source, target, record, older_than, all_records)):
            Err([cli_errors.InvalidArguments(reason="checks mark requires a record filter or --all.")]).unwrap()

        commands.mark_checks(
            CheckStatus(new_status),
            cwd=cwd,
            report=_report_value(report).unwrap(),
            if_current=if_current,
            selection=selection,
            check_names=check or (),
            relation_filters=relation or (),
            statuses=[CheckStatus(name) for name in status or ()],
            sources=source or (),
            targets=target or (),
            record_ids=[RecordId(value) for value in record or ()],
            older_than=older_than,
        ).unwrap()


@checks_app.command("delete")
def delete_checks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    check_context: CheckContextOption,
    artifacts: RecordArtifactsArgument = None,
    directory: DirectoryOption = None,
    fileset: FilesetOption = None,
    files_from: FilesFromOption = None,
    match: MatchOption = None,
    check: CheckOption = None,
    relation: RelationOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    record: RecordOption = None,
    older_than: OlderThanOption = None,
    all_records: AllRecordsOption = False,
    outdated: OutdatedOption = False,
    unconfigured: UnconfiguredOption = False,
) -> None:
    """Permanently delete check records and their reports without confirmation.

    For configured checks, preview with checks query in the same context using the same filters, omitting --all.
    Repeat --record to delete just the IDs you reviewed. IDs outside the selection are skipped.
    Use --all for all current records of configured checks or --outdated for all their obsolete records,
    including those still awaiting a result. Deleted IDs cannot receive late results.
    Use --unconfigured without filters to delete all records of absent checks, even temporarily removed ones.
    These records are hidden from checks query.
    If no checks are configured, --unconfigured deletes every record in the selected context.
    """
    with _check_command_context(context, check_context) as cwd:
        selected = any((check, relation, status, source, target, record, older_than, all_records, outdated))
        if unconfigured:
            if selected or any((artifacts, directory, fileset, files_from, match)):
                reason = "Use --unconfigured alone, without record filters or --all."
                Err([cli_errors.InvalidArguments(reason=reason)]).unwrap()
            commands.delete_unconfigured_checks().unwrap()
            return

        selection = _record_selection(
            cwd=cwd,
            artifacts=artifacts,
            directory=directory,
            fileset=fileset,
            files_from=files_from,
            match=match,
            all_records=all_records,
        ).unwrap()
        if not selected and selection is None:
            reason = "checks delete requires a record filter, --all or --unconfigured."
            Err([cli_errors.InvalidArguments(reason=reason)]).unwrap()
        commands.delete_checks(
            cwd=cwd,
            selection=selection,
            check_names=check or (),
            relation_filters=relation or (),
            statuses=[CheckStatus(name) for name in status or ()],
            sources=source or (),
            targets=target or (),
            record_ids=[RecordId(value) for value in record or ()],
            older_than=older_than,
            obsolete=outdated,
        ).unwrap()


def _record_selection(  # noqa: CFQ002 - Check mutually exclusive Typer arguments before reading any input.
    *,
    cwd: PathInput,
    artifacts: list[ArtifactId] | None,
    directory: list[ArtifactId] | None,
    fileset: list[FilesetName] | None,
    files_from: list[str] | None,
    match: list[PairSelectionPolicy] | None,
    all_records: bool,
    processing: bool = False,
) -> Result[RecordSelection | None]:
    """Choose one file selection, rejecting conflicting options before reading standard input."""
    sources = bool(artifacts) + len(directory or ()) + len(fileset or ()) + len(files_from or ())
    if all_records and (sources or match):
        return Err([cli_errors.InvalidArguments(reason="Use --all without a direct file selection or --match.")])
    if sources > 1:
        reason = "Use only one of artifact paths, --directory, --fileset or --files-from -."
        return Err([cli_errors.InvalidArguments(reason=reason)])
    if match and len(match) > 1:
        return Err([cli_errors.InvalidArguments(reason="Supply --match at most once.")])
    policy = match[0] if match else None
    if not sources:
        if policy is None:
            return Ok(None)
        if not processing:
            reason = "--match requires artifact paths, --directory, --fileset or --files-from -."
            return Err([cli_errors.InvalidArguments(reason=reason)])
        return Ok(RecordSelection(files=None, policy=policy))
    if artifacts:
        return commands.normalize_record_artifacts(artifacts, policy=policy, cwd=cwd)
    if directory:
        return commands.normalize_record_directory(directory[0], policy=policy, cwd=cwd)
    if fileset:
        return Ok(RecordSelection(files=fileset[0], policy=policy))
    if files_from != ["-"]:
        return Err([cli_errors.InvalidArguments(reason="Use --files-from - to read paths from standard input.")])
    paths = _read_file_list()
    if paths.is_err():
        return Err(paths.unwrap_err())
    return Ok(RecordSelection(files=paths.unwrap(), policy=policy))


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


def _report_value(report: list[str] | None) -> Result[CheckReport | None]:
    """Use the last occurrence after checking for conflicting input sources."""
    if not report:
        return Ok(None)
    value = report[-1]
    return _read_report() if value == "-" else Ok(CheckReport(value))


def _read_report() -> Result[CheckReport]:
    """Read the whole report without translating line endings or stripping whitespace."""
    if sys.stdin is None:
        return Err([ReportReadFailed(reason="standard input is unavailable")])
    try:
        return Ok(CheckReport(sys.stdin.buffer.read().decode("utf-8")))
    except (OSError, ValueError) as error:
        return Err([ReportReadFailed(reason=str(error)).with_cause(error)])
