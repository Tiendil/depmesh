"""Execute fileset commands and parse selected paths."""

from collections.abc import Callable
from io import BytesIO

from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.result import Err, Ok, Result
from llm_tool_cli.paths import ProjectPathId, normalize_project_path_id

from depmesh.core.commands import CommandArguments, run_command
from depmesh.core.errors import CommandStartFailed
from depmesh.filesets import errors

type SourceResult = Result[frozenset[ProjectPathId]]


def load_command_paths(command: CommandArguments, parse: Callable[[bytes], SourceResult]) -> SourceResult:
    """Run a fileset command and parse stdout only on success."""
    result = run_command(command, cwd=project_config.get().project_dir, stdin=None, timeout=None)
    if result.is_err():
        (error,) = result.unwrap_err()
        assert isinstance(error, CommandStartFailed) and error.cause is not None
        return Err([errors.FilesetCommandStartFailed(reason=error.reason).with_cause(error.cause)])

    output = result.unwrap()
    if output.returncode:
        return Err([errors.FilesetCommandFailed(returncode=output.returncode, stderr=output.stderr_text)])
    return parse(output.stdout)


def parse_selected_paths(data: bytes) -> SourceResult:
    """Read one UTF-8 project path per line, returning the first error or the complete selection."""
    paths: set[ProjectPathId] = set()
    for number, line in enumerate(BytesIO(data), start=1):
        try:
            path = line.decode("utf-8").removesuffix("\r\n").removesuffix("\n")
        except UnicodeDecodeError as error:
            return Err([errors.InvalidPathEncoding(line=number).with_cause(error)])

        anchored = path if path.startswith("@/") else f"@/{path}"
        identity = normalize_project_path_id(anchored).ok()
        if not path or path.startswith("/") or "\r" in path or "\0" in path or identity is None:
            return Err([errors.InvalidSelectedPath(line=number, path=path)])
        paths.add(identity)

    return Ok(frozenset(paths))
