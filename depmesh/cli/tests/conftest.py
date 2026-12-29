import click
import pytest
from llm_tool_cli.core.tests.fixtures import isolated_settings
from typer.main import get_command

from depmesh.cli.application import app, initialize_settings

__all__ = ["isolated_settings"]


@pytest.fixture(scope="session")
def cli() -> click.Command:
    return get_command(app)


@pytest.fixture(autouse=True)
def initialized_settings(isolated_settings: None) -> None:
    initialize_settings()
