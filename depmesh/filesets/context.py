"""File states and content digests in the active project."""

from __future__ import annotations

import hashlib
import stat
from collections.abc import Iterable
from typing import assert_never

from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId, ResolvedProjectPath, resolve_project_path
from llm_tool_cli.paths.errors import PathResolutionFailed

from depmesh.domain.entities import FileState
from depmesh.filesets.entities import FileDigest, FileDigests
from depmesh.filesets.errors import FileReadFailed


@unwrap_to_error
def file_state(identity: ProjectPathId) -> Result[FileState | None]:
    """Check a file in the active project, returning None for existing non-regular paths."""
    path = resolve_project_path(identity, project_config.get().project_dir).unwrap()
    return _resolved_file_state(path)


def _resolved_file_state(path: ResolvedProjectPath) -> Result[FileState | None]:
    """Classify a resolved project path without reading its contents."""
    try:
        mode = path.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return Ok(FileState.missing)
    except OSError as error:
        return Err([PathResolutionFailed(path=str(path), reason=str(error)).with_cause(error)])
    return Ok(FileState.present if stat.S_ISREG(mode) else None)


@unwrap_to_error
def read_file_digests(paths: Iterable[ProjectPathId]) -> Result[FileDigests]:
    """Map regular files to SHA-256 digest bytes and missing paths to None.

    Symbolic links below the project root and read errors fail the whole request.
    Directories and other nonregular entries are omitted.
    """
    digests: FileDigests = {}
    for identity in sorted(set(paths)):
        path = resolve_project_path(identity, project_config.get().project_dir).unwrap()
        state = _resolved_file_state(path).unwrap()
        match state:
            case None:
                continue
            case FileState.missing:
                digests[identity] = None
            case FileState.present:
                try:
                    with path.open("rb") as stream:
                        digests[identity] = FileDigest(hashlib.file_digest(stream, "sha256").digest())
                except OSError as error:
                    return Err([FileReadFailed(path=identity, reason=str(error)).with_cause(error)])
            case _:
                assert_never(state)
    return Ok(digests)
