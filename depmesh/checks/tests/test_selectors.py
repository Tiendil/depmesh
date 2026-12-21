from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from depmesh.checks import FileSelectorCache, errors, file_selector_cache, resolve_file_selections
from depmesh.checks.entities import (
    ALL_FILES,
    CheckFileSelection,
    CheckMode,
    CheckName,
    FileSelectorDefinition,
    FileSelectorName,
    PairSelectionPolicy,
)
from depmesh.checks.selectors import _run_file_selector


@pytest.mark.usefixtures("project_settings")
class TestFileSelectorCache:
    def test_select__runs_each_requested_name_once_for_identical_commands(self, tmp_path: Path) -> None:
        first, second = FileSelectorName("branch"), FileSelectorName("local")
        script = "with open('runs', 'a') as log:\n    log.write('x')\n    print(log.tell())"
        command = (sys.executable, "-c", script)
        cache = FileSelectorCache({first: command, second: command, FileSelectorName("unused"): command})

        assert not (tmp_path / "runs").exists()
        assert cache.select(first).unwrap() == {"@/1"}
        assert cache.select(second).unwrap() == {"@/2"}
        assert cache.select(first).unwrap() == {"@/1"}
        assert (tmp_path / "runs").read_text() == "xx"

    def test_select__reuses_failure_until_the_next_cache(self, tmp_path: Path) -> None:
        name = FileSelectorName("changes")
        script = tmp_path / "changed.py"
        commands = {name: (sys.executable, script.name)}
        cache = FileSelectorCache(commands)
        script.write_text("raise SystemExit(7)")

        failure = cache.select(name).unwrap_err()
        assert failure == [errors.FileSelectorFailed(scope=("file selector `changes`",), returncode=7, stderr="")]

        script.write_text("print('fixed.py')")
        assert cache.select(name).unwrap_err() == failure
        assert FileSelectorCache(commands).select(name).unwrap() == {"@/fixed.py"}


class TestResolveFileSelections:
    def test_empty_input_needs_no_cache(self) -> None:
        assert resolve_file_selections({}).unwrap() == {}

    def test_all_files_need_no_cache(self) -> None:
        check = CheckName("review")
        mode = CheckMode(files=ALL_FILES, policy=PairSelectionPolicy.both)

        assert resolve_file_selections({check: mode}).unwrap() == {
            check: CheckFileSelection(paths=None, policy=PairSelectionPolicy.both)
        }

    @pytest.mark.usefixtures("project_settings")
    def test_distinguishes_empty_selector_output_from_all_files(self) -> None:
        empty = FileSelectorName("empty")
        modes = {
            CheckName("review"): CheckMode(files=empty, policy=PairSelectionPolicy.either),
            CheckName("audit"): CheckMode(files=ALL_FILES, policy=PairSelectionPolicy.either),
        }

        with file_selector_cache.scope(FileSelectorCache({empty: (sys.executable, "-c", "pass")})):
            selected = resolve_file_selections(modes).unwrap()

        assert selected[CheckName("review")].paths == frozenset()
        assert selected[CheckName("audit")].paths is None

    @pytest.mark.usefixtures("project_settings")
    def test_shares_cached_paths_across_checks_and_calls_preserving_order_and_policies(self) -> None:
        changes = FileSelectorName("changes")
        cache = FileSelectorCache({changes: (sys.executable, "-c", "print('src/file.py')")})
        review, audit = CheckName("review"), CheckName("audit")
        modes = {
            review: CheckMode(files=changes, policy=PairSelectionPolicy.source),
            audit: CheckMode(files=changes, policy=PairSelectionPolicy.target),
        }

        with file_selector_cache.scope(cache):
            selected = resolve_file_selections(modes).unwrap()
            repeated = resolve_file_selections({audit: modes[audit]}).unwrap()

        paths = cache.select(changes).unwrap()
        assert paths == {"@/src/file.py"}
        assert list(selected.items()) == [
            (review, CheckFileSelection(paths=paths, policy=PairSelectionPolicy.source)),
            (audit, CheckFileSelection(paths=paths, policy=PairSelectionPolicy.target)),
        ]
        assert selected[review].paths is selected[audit].paths is repeated[audit].paths is paths

    @pytest.mark.usefixtures("project_settings")
    def test_runs_only_requested_selectors_in_order_until_first_failure(self, tmp_path: Path) -> None:
        first, failed, later = FileSelectorName("first"), FileSelectorName("failed"), FileSelectorName("later")
        script = (
            "import sys\n"
            "with open('runs', 'a') as log:\n    print(sys.argv[1], file=log)\n"
            "sys.exit(int(sys.argv[2]))"
        )
        command = (sys.executable, "-c", script)
        cache = FileSelectorCache(
            {
                FileSelectorName("unused"): (*command, "unused", "0"),
                later: (*command, "later", "0"),
                failed: (*command, "failed", "7"),
                first: (*command, "first", "0"),
            }
        )
        modes = {
            CheckName("review"): CheckMode(files=first, policy=PairSelectionPolicy.source),
            CheckName("audit"): CheckMode(files=failed, policy=PairSelectionPolicy.both),
            CheckName("links"): CheckMode(files=later, policy=PairSelectionPolicy.target),
        }

        with file_selector_cache.scope(cache):
            result = resolve_file_selections(modes)

        assert result.unwrap_err() == [
            errors.FileSelectorFailed(scope=("file selector `failed`",), returncode=7, stderr="")
        ]
        assert (tmp_path / "runs").read_text().splitlines() == ["first", "failed"]


@pytest.mark.usefixtures("project_settings")
class TestRunFileSelector:
    def test_runs_in_configuration_root_with_literal_arguments(self, tmp_path: Path) -> None:
        script = tmp_path / "list files.py"
        script.write_text('import sys\nprint("|".join(sys.argv[1:]))\n')
        command = (sys.executable, script.name, " a b ", "", "$HOME", "*.py")

        assert _run_file_selector(FileSelectorName("changes"), command).unwrap() == {"@/ a b ||$HOME|*.py"}

    def test_leaves_caller_input_unread_and_accepts_empty_output(self, tmp_path: Path) -> None:
        command = (sys.executable, "-c", "import sys\nsys.stdout.buffer.write(sys.stdin.buffer.read())")
        source = tmp_path / "input"
        source.write_bytes(b"caller.py")

        with os.fdopen(os.dup(0), "rb") as saved, source.open("rb") as stream:
            os.dup2(stream.fileno(), 0)
            try:
                result = _run_file_selector(FileSelectorName("changes"), command)
            finally:
                os.dup2(saved.fileno(), 0)
            assert stream.read() == b"caller.py"

        assert result.unwrap() == frozenset()

    def test_selects_normalized_stdout_paths_only(self, capfd: pytest.CaptureFixture[str]) -> None:
        script = (
            "import sys\n"
            "sys.stdout.buffer.write(b'src/./file\\r\\n@/src/file\\nother')\n"
            "sys.stderr.buffer.write(b'\\xff')"
        )
        result = _run_file_selector(FileSelectorName("changes"), (sys.executable, "-c", script))

        assert result.unwrap() == {"@/src/file", "@/other"}
        assert capfd.readouterr() == ("", "")

    @pytest.mark.parametrize(
        ("command", "cause"),
        [(("./missing",), FileNotFoundError), ((sys.executable, "bad\x00argument"), ValueError)],
    )
    def test_reports_start_failure_with_cause(self, command: FileSelectorDefinition, cause: type[Exception]) -> None:
        (error,) = _run_file_selector(FileSelectorName("changes"), command).unwrap_err()

        assert isinstance(error, errors.FileSelectorStartFailed)
        assert error.scope == ("file selector `changes`",)
        assert isinstance(error.cause, cause)
        assert error.reason

    def test_reports_nonzero_exit_before_parsing_stdout(self) -> None:
        script = (
            "import sys\n"
            "sys.stdout.buffer.write(b'\\xff')\n"
            "sys.stderr.buffer.write(b' failed \\xff \\r\\n')\n"
            "sys.exit(7)"
        )
        result = _run_file_selector(FileSelectorName("branch"), (sys.executable, "-c", script))

        assert result.unwrap_err() == [
            errors.FileSelectorFailed(scope=("file selector `branch`",), returncode=7, stderr=" failed \ufffd \r\n")
        ]

    def test_reports_invalid_path_in_selector_scope(self) -> None:
        command = (sys.executable, "-c", "print('first\\n../bad')")

        assert _run_file_selector(FileSelectorName("branch"), command).unwrap_err() == [
            errors.InvalidSelectedPath(scope=("file selector `branch`",), line=2, path="../bad")
        ]

    def test_reports_invalid_encoding_in_selector_scope(self) -> None:
        command = (sys.executable, "-c", "import sys\nsys.stdout.buffer.write(b'file\\n\\xff')")

        (error,) = _run_file_selector(FileSelectorName("branch"), command).unwrap_err()

        assert isinstance(error, errors.InvalidPathEncoding)
        assert error.scope == ("file selector `branch`",)
        assert error.line == 2
        assert isinstance(error.cause, UnicodeDecodeError)
