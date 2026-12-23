from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pydantic
import typer
from llm_tool_cli.cli.application import create_app
from llm_tool_cli.cli.commands.cache import register_cache_clean_command
from llm_tool_cli.cli.commands.initialization import register_init_command
from llm_tool_cli.cli.commands.skills import register_skill_command
from llm_tool_cli.cli.commands.version import register_version_command
from llm_tool_cli.cli.context import command_context
from llm_tool_cli.config import load_project_config, project_context
from llm_tool_cli.core import settings
from llm_tool_cli.core.entities import ToolName
from llm_tool_cli.core.result import Ok, Result
from llm_tool_cli.paths import PathInput

from depmesh.checks import FileSelectorCache, file_selector_cache
from depmesh.checks.entities import DEFAULT_MODE_NAME, CheckStatus, RecordId, RecordLimit
from depmesh.cli.entities import (
    ArtifactsArgument,
    CheckOption,
    LimitOption,
    ModeOption,
    QueryModeOption,
    RecordOption,
    RelationOption,
    SourceOption,
    StatusOption,
    TargetOption,
)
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


@checks_app.command("query")
def query_checks(  # noqa: CFQ002 - Typer needs a separate parameter for each option.
    context: typer.Context,
    mode: QueryModeOption = None,
    check: CheckOption = None,
    relation: RelationOption = None,
    status: StatusOption = None,
    source: SourceOption = None,
    target: TargetOption = None,
    record: RecordOption = None,
    limit: LimitOption = None,
) -> None:
    """Show current records of configured checks across scans without changing the queue.

    File states reflect the last scan of each pair. Combine filters to narrow the results.
    A query with no matches succeeds and prints nothing.
    Use --status pending --limit 10 for the first ten pending records in queue order.
    """
    with _workspace_command_context(context) as cwd:
        commands.query_checks(
            cwd=cwd,
            mode=mode,
            check_names=check or (),
            relation_filters=relation or (),
            statuses=[CheckStatus(name) for name in status or ()],
            sources=source or (),
            targets=target or (),
            record_ids=[RecordId(value) for value in record or ()],
            limit=RecordLimit(limit) if limit is not None else None,
        ).unwrap()
