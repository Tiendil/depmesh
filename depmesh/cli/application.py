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
from llm_tool_cli.core.result import Err, Ok, Result
from llm_tool_cli.paths import PathInput

from depmesh.checks import FileSelectorCache, file_selector_cache
from depmesh.checks.entities import (
    DEFAULT_MODE_NAME,
    PENDING,
    CheckReport,
    CheckStatus,
    RecordId,
    RecordLimit,
    RecordQueryScope,
)
from depmesh.cli.entities import (
    AllRecordsOption,
    ArtifactsArgument,
    CheckOption,
    FrontierOption,
    LimitOption,
    ModeOption,
    OlderThanOption,
    OutdatedOption,
    RecordModeOption,
    RecordOption,
    RelationOption,
    ReportOption,
    SourceOption,
    StatusArgument,
    StatusOption,
    TargetOption,
    UnconfiguredOption,
)
from depmesh.cli.errors import ReportReadFailed
from depmesh.protocol import SkillDocument
from depmesh.runtime import commands
from depmesh.storage import Storage, selected_cache, storage
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace

app = create_app(help="Inspect configured relations, dependencies, filesets, and checks.")
filesets_app = typer.Typer(help="List filesets and inspect artifact memberships.", no_args_is_help=True)
app.add_typer(filesets_app, name="filesets")
checks_app = typer.Typer(help="Manage check records for related files.", no_args_is_help=True)
app.add_typer(checks_app, name="checks")
cache_app = typer.Typer(help="Manage the selected Depmesh cache.", no_args_is_help=True)
app.add_typer(cache_app, name="cache")
register_cache_clean_command(
    cache_app,
    cache_factory=lambda context: Ok(selected_cache()),
    help=(
        "Delete the current project's cache, including pending checks and retained results, without confirmation. "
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
        config = load_project_config(Config).unwrap()
        context.with_resource(workspace.scope(construct_workspace(config)))
        context.with_resource(file_selector_cache.scope(FileSelectorCache(workspace.get().file_selectors)))
        state = Storage()
        context.with_resource(storage.scope(state))
        context.call_on_close(state.close)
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


@filesets_app.command("inspect")
def inspect_filesets(context: typer.Context, artifacts: ArtifactsArgument) -> None:
    """Show fileset memberships and resolved properties for one or more artifact paths."""
    with _workspace_command_context(context) as cwd:
        commands.inspect_fileset_memberships(artifacts, cwd=cwd).unwrap()


@app.command("relations")
def relations(context: typer.Context) -> None:
    with _workspace_command_context(context):
        commands.relations().unwrap()


@checks_app.command("scan")
def scan_checks(
    context: typer.Context,
    mode: ModeOption = DEFAULT_MODE_NAME,
    check: CheckOption = None,
    relation: RelationOption = None,
) -> None:
    """Update cached records for selected pairs without running checkers.

    Scan runs the required file selectors and queues new file versions as pending.
    Observed changes invalidate stale records across all configured checks.
    Each project has its own queue. Use --cache-dir before checks for a separate queue in the same project.
    By default, include all checks that support the requested mode. Either relation ID selects the same checks.
    """
    with _workspace_command_context(context):
        commands.scan_checks(mode, check_names=check or (), relation_filters=relation or ()).unwrap()


@checks_app.command("summary")
def summarize_checks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    mode: RecordModeOption = None,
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
    with _workspace_command_context(context) as cwd:
        commands.summarize_checks(
            cwd=cwd,
            mode=mode,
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
    mode: RecordModeOption = None,
    check: CheckOption = None,
    relation: RelationOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    record: RecordOption = None,
    older_than: OlderThanOption = None,
    outdated: OutdatedOption = False,
    frontier: FrontierOption = False,
    limit: LimitOption = None,
) -> None:
    """Show current or obsolete records of configured checks without changing the queue.

    By default, show current records. Use --outdated to preview obsolete results before deletion.
    File states reflect the scan that matched each record. Combine filters to narrow the results.
    A query with no matches succeeds and prints nothing.
    Use --status pending --limit 10 for the first ten pending records in queue order.
    Add --frontier for current records that can run first. Records in a cycle can run together.
    """
    with _workspace_command_context(context) as cwd:
        if outdated and frontier:
            Err([cli_errors.InvalidArguments(reason="--outdated and --frontier cannot be used together.")]).unwrap()
        scope = RecordQueryScope.current
        if outdated:
            scope = RecordQueryScope.obsolete
        elif frontier:
            scope = RecordQueryScope.frontier
        commands.query_checks(
            cwd=cwd,
            mode=mode,
            check_names=check or (),
            relation_filters=relation or (),
            statuses=[CheckStatus(name) for name in status or ()],
            sources=source or (),
            targets=target or (),
            record_ids=[RecordId(value) for value in record or ()],
            older_than=older_than,
            scope=scope,
            limit=RecordLimit(limit) if limit is not None else None,
        ).unwrap()


@checks_app.command("mark")
def mark_checks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    new_status: StatusArgument,
    mode: RecordModeOption = None,
    check: CheckOption = None,
    relation: RelationOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    record: RecordOption = None,
    older_than: OlderThanOption = None,
    all_records: AllRecordsOption = False,
    report: ReportOption = None,
) -> None:
    """Record a result or requeue current records without scanning files.

    Supply a filter or --all. Preview matches with checks query using the same filters.
    Every matching check must allow the new STATUS. --status filters by the previous status.
    Use pending to requeue completed records and remove their reports.
    Each --record ID must still be visible and current. All changes succeed or fail together.
    """
    with _workspace_command_context(context) as cwd:
        if not any((mode, check, relation, status, source, target, record, older_than, all_records)):
            Err([cli_errors.InvalidArguments(reason="checks mark requires a record filter or --all.")]).unwrap()
        if all_records and mode is not None:
            Err([cli_errors.InvalidArguments(reason="--all and --mode cannot be used together.")]).unwrap()
        if new_status == PENDING and report is not None:
            Err([cli_errors.InvalidArguments(reason="A pending record cannot have a report. Omit --report.")]).unwrap()

        result_report = None
        if report is not None:
            result_report = _read_report().unwrap() if report == "-" else CheckReport(report)
        commands.mark_checks(
            CheckStatus(new_status),
            cwd=cwd,
            report=result_report,
            mode=mode,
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
    mode: RecordModeOption = None,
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

    For configured checks, preview with checks query using the same filters, omitting --all.
    Repeat --record to delete just the IDs you reviewed. IDs outside the selection are skipped.
    Use --all for all current records of configured checks or --outdated for their obsolete results.
    Use --unconfigured alone to delete all records of absent checks, even temporarily removed ones.
    These records are hidden from checks query.
    If no checks are configured, --unconfigured deletes every record in this project's cache.
    """
    with _workspace_command_context(context) as cwd:
        selected = any((mode, check, relation, status, source, target, record, older_than, all_records, outdated))
        if unconfigured:
            if selected:
                reason = "Use --unconfigured alone, without record filters or --all."
                Err([cli_errors.InvalidArguments(reason=reason)]).unwrap()
            commands.delete_unconfigured_checks().unwrap()
            return

        if not selected:
            reason = "checks delete requires a record filter, --all or --unconfigured."
            Err([cli_errors.InvalidArguments(reason=reason)]).unwrap()
        if all_records and mode is not None:
            Err([cli_errors.InvalidArguments(reason="--all and --mode cannot be used together.")]).unwrap()
        commands.delete_checks(
            cwd=cwd,
            mode=mode,
            check_names=check or (),
            relation_filters=relation or (),
            statuses=[CheckStatus(name) for name in status or ()],
            sources=source or (),
            targets=target or (),
            record_ids=[RecordId(value) for value in record or ()],
            older_than=older_than,
            obsolete=outdated,
        ).unwrap()


def _read_report() -> Result[CheckReport]:
    """Read the whole report without translating line endings or stripping whitespace."""
    if sys.stdin is None:
        return Err([ReportReadFailed(reason="standard input is unavailable")])
    try:
        return Ok(CheckReport(sys.stdin.buffer.read().decode("utf-8")))
    except (OSError, ValueError) as error:
        return Err([ReportReadFailed(reason=str(error)).with_cause(error)])
