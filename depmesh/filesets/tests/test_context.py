from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest
from llm_tool_cli.paths import ProjectPathId, ResolvedProjectPath
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from pytest_mock import MockerFixture

from depmesh.domain.entities import FileState
from depmesh.filesets import file_state, read_file_digests
from depmesh.filesets.context import _resolved_file_state
from depmesh.filesets.errors import FileReadFailed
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

    def test_checks_metadata_without_opening_the_file(self, tmp_path: Path, mocker: MockerFixture) -> None:
        make_files(tmp_path, "a.py")
        opened = mocker.spy(Path, "open")

        assert file_state(ProjectPathId("@/a.py")).unwrap() == FileState.present
        opened.assert_not_called()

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


class TestResolvedFileState:
    @pytest.mark.parametrize(
        ("name", "state"),
        [("file", FileState.present), ("missing", FileState.missing), ("file/child", FileState.missing), (".", None)],
    )
    def test_classifies_resolved_path(self, tmp_path: Path, name: str, state: FileState | None) -> None:
        make_files(tmp_path, "file")

        assert _resolved_file_state(ResolvedProjectPath(tmp_path / name)).unwrap() == state

    def test_reports_metadata_failure(self, tmp_path: Path, mocker: MockerFixture) -> None:
        mocker.patch.object(Path, "lstat", side_effect=PermissionError("permission denied"))

        (error,) = _resolved_file_state(ResolvedProjectPath(tmp_path / "locked.py")).unwrap_err()

        assert isinstance(error, PathResolutionFailed)
        assert error.path == str(tmp_path / "locked.py")
        assert error.reason == "permission denied"
        assert isinstance(error.cause, PermissionError)


@pytest.mark.usefixtures("project_settings")
class TestReadFileDigests:
    def test_empty_input(self) -> None:
        assert read_file_digests([]).unwrap() == {}

    def test_reads_distinct_regular_files_once_in_path_order(self, tmp_path: Path, mocker: MockerFixture) -> None:
        data = b"\x00\xff\r\n"
        (tmp_path / "binary").write_bytes(data)
        (tmp_path / "empty").touch()
        (tmp_path / "directory").mkdir()
        binary, empty = ProjectPathId("@/binary"), ProjectPathId("@/empty")
        missing, directory = ProjectPathId("@/missing"), ProjectPathId("@/directory")
        opened = mocker.spy(Path, "open")

        result = read_file_digests(iter([missing, empty, binary, directory, binary, missing])).unwrap()

        assert list(result.items()) == [
            (binary, hashlib.sha256(data).digest()),
            (empty, hashlib.sha256(b"").digest()),
            (missing, None),
        ]
        assert [call.args[0] for call in opened.call_args_list] == [tmp_path / "binary", tmp_path / "empty"]

    def test_reads_current_contents_on_each_call(self, tmp_path: Path) -> None:
        path = ProjectPathId("@/a")
        (tmp_path / "a").write_bytes(b"old")
        assert read_file_digests([path]).unwrap() == {path: hashlib.sha256(b"old").digest()}

        (tmp_path / "a").write_bytes(b"new")
        assert read_file_digests([path]).unwrap() == {path: hashlib.sha256(b"new").digest()}

    def test_stops_at_first_path_failure(self, tmp_path: Path, mocker: MockerFixture) -> None:
        make_files(tmp_path, "a", "c")
        (tmp_path / "b").symlink_to(tmp_path / "a")
        opened = mocker.spy(Path, "open")

        result = read_file_digests([ProjectPathId("@/c"), ProjectPathId("@/b"), ProjectPathId("@/a")])

        assert result.unwrap_err() == [InvalidProjectPath(path=str(tmp_path / "b"))]
        assert [call.args[0] for call in opened.call_args_list] == [tmp_path / "a"]

    @pytest.mark.parametrize(("owner", "method"), [(Path, "open"), (hashlib, "file_digest")], ids=["open", "read"])
    def test_reports_failed_file_access(
        self, tmp_path: Path, mocker: MockerFixture, owner: object, method: str
    ) -> None:
        make_files(tmp_path, "a", "b")
        cause = OSError("read failed")
        operation = mocker.patch.object(owner, method, side_effect=cause)

        (error,) = read_file_digests([ProjectPathId("@/b"), ProjectPathId("@/a")]).unwrap_err()

        assert isinstance(error, FileReadFailed)
        assert error.path == "@/a"
        assert error.reason == str(cause)
        assert error.cause == cause
        operation.assert_called_once()
