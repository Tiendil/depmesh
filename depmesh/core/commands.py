"""Validate command arguments and run external programs with byte streams."""

import subprocess  # noqa: S404
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Annotated

import pydantic
from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.core.result import Err, Ok, Result

from depmesh.core.errors import CommandStartFailed, CommandTimedOut


def _validate_command(value: object) -> object:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("a command must be a nonempty array of strings")
    if value[0] == "":
        raise ValueError("a command must start with a nonempty executable name or path")
    return value


CommandArguments = Annotated[
    tuple[pydantic.StrictStr, ...],
    pydantic.BeforeValidator(_validate_command),
]


class CommandOutput(BaseEntity):
    returncode: int
    stdout: bytes
    stderr: bytes

    @property
    def stderr_text(self) -> str:
        return self.stderr.decode("utf-8", errors="replace")


# TODO: Replace the runner when llm_tool_cli supports a working directory, disconnected or
# piped stdin, separate byte streams for stdout and stderr, and a per-command timeout.
def run_command(
    command: Sequence[str], *, cwd: Path, stdin: bytes | None, timeout: timedelta | None
) -> Result[CommandOutput]:
    """Run a command directly and return its output for any exit code.

    stdin=None disconnects input. timeout=None allows unlimited execution. A finite
    timeout must fit in a single poll() wait. A failure carries the original exception in one
    CommandStartFailed or, only when a timeout was supplied, one CommandTimedOut.
    """
    try:
        process = subprocess.Popen(  # noqa: S603
            command,
            cwd=cwd,
            stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except (OSError, ValueError) as error:
        return Err([CommandStartFailed(reason=str(error)).with_cause(error)])

    with process:
        try:
            stdout, stderr = process.communicate(
                stdin, timeout=timeout.total_seconds() if timeout is not None else None
            )
        except subprocess.TimeoutExpired as error:
            process.kill()
            assert timeout is not None
            return Err([CommandTimedOut(timeout=timeout).with_cause(error)])
        except BaseException:
            # Reap the child on interruption without waiting for it to finish its work.
            process.kill()
            raise

    return Ok(CommandOutput(returncode=process.returncode, stdout=stdout, stderr=stderr))
