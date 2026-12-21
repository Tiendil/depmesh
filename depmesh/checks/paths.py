"""Parse the paths selected for relation checks."""

from io import BytesIO

from llm_tool_cli.core.result import Err, Ok, Result
from llm_tool_cli.paths import ProjectPathId, normalize_project_path_id

from depmesh.checks import errors


def parse_selected_paths(data: bytes) -> Result[frozenset[ProjectPathId]]:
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
