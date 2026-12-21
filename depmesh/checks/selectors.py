"""Run configured file selectors for relation checks."""

import subprocess  # noqa: S404

from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.context import ContextValue
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Result
from llm_tool_cli.paths import ProjectPathId

from depmesh.checks import errors
from depmesh.checks.entities import FileSelectorDefinition, FileSelectorDefinitions, FileSelectorName
from depmesh.checks.paths import parse_selected_paths

type FileSelectorResult = Result[frozenset[ProjectPathId]]


class FileSelectorCache:
    """Share each named selector's first result within one command."""

    __slots__ = ("_commands", "_results")

    def __init__(self, commands: FileSelectorDefinitions) -> None:
        self._commands = commands
        self._results: dict[FileSelectorName, FileSelectorResult] = {}

    def select(self, name: FileSelectorName) -> FileSelectorResult:
        """Return a declared selector's paths or its first failure without retrying."""
        if name not in self._results:
            self._results[name] = _run_file_selector(name, self._commands[name])
        return self._results[name]


file_selector_cache = ContextValue[FileSelectorCache]("file_selector_cache")


def _run_file_selector(name: FileSelectorName, command: FileSelectorDefinition) -> FileSelectorResult:
    """Run one selector in the configuration root and parse its output only on success."""
    root = project_config.get().project_dir
    with error_scope(f"file selector `{name}`", environment=True):
        # TODO: Replace this call when llm_tool_cli can run a command with a chosen working
        # directory, disconnected stdin and separate byte streams for stdout and stderr.
        try:
            process = subprocess.run(  # noqa: S603
                command, cwd=root, stdin=subprocess.DEVNULL, capture_output=True, check=False
            )
        except (OSError, ValueError) as error:
            # An embedded NUL in an argument prevents startup with ValueError.
            return Err([errors.FileSelectorStartFailed(reason=str(error)).with_cause(error)])

        if process.returncode:
            stderr = process.stderr.decode("utf-8", errors="replace")
            return Err([errors.FileSelectorFailed(returncode=process.returncode, stderr=stderr)])
        return parse_selected_paths(process.stdout)
