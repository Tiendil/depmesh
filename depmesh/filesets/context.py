"""Checks against the active project and workspace."""

from __future__ import annotations

import stat

from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId, resolve_project_path
from llm_tool_cli.paths.errors import PathResolutionFailed

from depmesh.domain.entities import FileState
from depmesh.filesets import errors
from depmesh.filesets.entities import FilesetName


def validate_known_fileset(fileset: FilesetName) -> Result[None]:
    from depmesh.workspace import workspace

    if fileset not in workspace.get().catalog.definitions:
        return Err([errors.UnknownFileset(fileset=fileset)])
    return Ok(None)


@unwrap_to_error
def file_state(identity: ProjectPathId) -> Result[FileState | None]:
    """Check a file in the active project, returning None for existing non-regular paths."""
    path = resolve_project_path(identity, project_config.get().project_dir).unwrap()
    try:
        mode = path.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return Ok(FileState.missing)
    except OSError as error:
        return Err([PathResolutionFailed(path=str(path), reason=str(error)).with_cause(error)])
    return Ok(FileState.present if stat.S_ISREG(mode) else None)
