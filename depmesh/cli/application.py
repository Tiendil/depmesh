from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pydantic
import typer
from llm_tool_cli.cli.application import create_app
from llm_tool_cli.cli.commands.initialization import register_init_command
from llm_tool_cli.cli.commands.skills import register_skill_command
from llm_tool_cli.cli.commands.version import register_version_command
from llm_tool_cli.cli.context import command_context
from llm_tool_cli.config import load_project
from llm_tool_cli.core import settings
from llm_tool_cli.core.entities import ToolName
from llm_tool_cli.core.result import Result
from llm_tool_cli.paths import PathInput

from depmesh.checks import FileSelectorCache, file_selector_cache
from depmesh.checks.entities import DEFAULT_MODE_NAME
from depmesh.cli.entities import ArtifactsArgument, CheckOption, ModeOption, RelationOption
from depmesh.protocol import SkillDocument
from depmesh.runtime import commands
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace

app = create_app(help="Inspect configured relations, dependencies, filesets, and checks.")
filesets_app = typer.Typer(help="List filesets and inspect artifact memberships.", no_args_is_help=True)
app.add_typer(filesets_app, name="filesets")
checks_app = typer.Typer(help="Count file pairs selected for configured checks.", no_args_is_help=True)
app.add_typer(checks_app, name="checks")
register_skill_command(app, package="depmesh.skills", documents=SkillDocument)
register_version_command(app, distribution="depmesh")
register_init_command(app, config_class=Config, package="depmesh.workspace", template="base_config.toml")


def _validate_config(config: pydantic.BaseModel) -> Result[None]:
    # Both load_project and the registered init command use Config as their schema.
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
        config = context.with_resource(load_project(Config, cwd=cwd, path=command.config_input)).unwrap()
        context.with_resource(workspace.scope(construct_workspace(config)))
        context.with_resource(file_selector_cache.scope(FileSelectorCache(workspace.get().file_selectors)))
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
    """Count selected pairs and examine both files without running checks or storing results.

    Scan runs the file selector commands required by the selected checks.
    By default, include all checks that support the requested mode. Either relation ID selects the same checks.
    """
    with _workspace_command_context(context):
        commands.scan_checks(mode, check_names=check or (), relation_filters=relation or ()).unwrap()
