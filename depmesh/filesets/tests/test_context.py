from __future__ import annotations

import os
from pathlib import Path

import pytest
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from pytest_mock import MockerFixture

from depmesh.domain.entities import FileState
from depmesh.filesets import errors, file_state
from depmesh.filesets.context import validate_known_fileset
from depmesh.filesets.entities import FilesetName
from depmesh.filesets.tests.make import define, exact, make_files, make_valid_catalog, workspace_scope


class TestValidateKnownFileset:
    def test_declared_name_is_valid(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/a.py")))

        with workspace_scope(catalog):
            assert validate_known_fileset(FilesetName("subject")).unwrap() is None

    def test_unknown_name_is_error(self) -> None:
        with workspace_scope():
            assert validate_known_fileset(FilesetName("absent")).unwrap_err() == [
                errors.UnknownFileset(fileset=FilesetName("absent"))
            ]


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
