import json
from datetime import timedelta
from typing import Annotated

import pydantic
from llm_tool_cli.core import errors as shared_errors


def diagnostic_text(value: str) -> str:
    """Keep arbitrary diagnostics on one metadata line in all protocols."""
    if not value.isprintable() or value.startswith('"'):
        return json.dumps(value)
    return value


DiagnosticText = Annotated[str, pydantic.PlainSerializer(diagnostic_text, when_used="json")]


class InternalError(shared_errors.InternalError):
    """Root for internal project exceptions."""


class EnvironmentError(shared_errors.EnvironmentError):
    """Root for expected project failures returned as values."""

    code: str = "project_error"
    message: str = "The request could not be completed."


class CommandStartFailed(EnvironmentError):
    code: str = "command_start_failed"
    message: str = "Could not start the command ({error.reason})."
    reason: DiagnosticText


class CommandTimedOut(EnvironmentError):
    code: str = "command_timed_out"
    message: str = "The command exceeded its timeout of {error.timeout}."
    timeout: timedelta
