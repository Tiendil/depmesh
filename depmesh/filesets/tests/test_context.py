from __future__ import annotations

import os
from pathlib import Path

import pytest
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from pytest_mock import MockerFixture

from depmesh.domain.entities import FileState
from depmesh.filesets import file_state
from depmesh.filesets.tests.make import make_files


@pytest.mark.usefixtures("project_settings")
class TestFileState:
    @pytest.mark.parametrize(
        ("identity", "expected"),
        [
            ("@/a.py", FileState.present),
            ("@/missing.py", FileState.missing),
            ("@/a.py/child", FileState.missing),
            ("@/directory.py", None),
            ("@/", None),
        ],
    )
    def test_distinguishes_regular_files_missing_paths_and_directories(
        self, tmp_path: Path, identity: str, expected: FileState | None
    ) -> None:
        make_files(tmp_path, "a.py")
        (tmp_path / "directory.py").mkdir()
        path = ProjectPathId(identity)

        assert file_state(path).unwrap() == expected

    @pytest.mark.parametrize("target_exists", [False, True])
    def test_symlink_is_rejected_even_if_target_is_missing(self, tmp_path: Path, target_exists: bool) -> None:
        target = tmp_path / "target.py"
        if target_exists:
            target.touch()
        (tmp_path / "link.py").symlink_to(target)

        assert file_state(ProjectPathId("@/link.py")).is_err(InvalidProjectPath)

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO creation is unavailable.")
    def test_nonregular_entry_has_no_state(self, tmp_path: Path) -> None:
        os.mkfifo(tmp_path / "pipe.py")

        assert file_state(ProjectPathId("@/pipe.py")).unwrap() is None

    def test_propagates_access_failure(self, tmp_path: Path, mocker: MockerFixture) -> None:
        original_lstat = Path.lstat

        def lstat(path: Path) -> os.stat_result:
            if path == tmp_path / "locked.py":
                raise PermissionError("permission denied")
            return original_lstat(path)

        mocker.patch.object(Path, "lstat", autospec=True, side_effect=lstat)

        assert file_state(ProjectPathId("@/locked.py")).is_err(PathResolutionFailed)
