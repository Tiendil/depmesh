from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from depmesh.checks import errors, run_file_selector
from depmesh.checks.entities import FileSelectorDefinition, FileSelectorName


@pytest.mark.usefixtures("project_settings")
class TestRunFileSelector:
    def test_runs_in_configuration_root_with_literal_arguments(self, tmp_path: Path) -> None:
        script = tmp_path / "list files.py"
        script.write_text('import sys\nprint("|".join(sys.argv[1:]))\n')
        command = (sys.executable, script.name, " a b ", "", "$HOME", "*.py")

        assert run_file_selector(FileSelectorName("changes"), command).unwrap() == {"@/ a b ||$HOME|*.py"}

    def test_leaves_caller_input_unread_and_accepts_empty_output(self, tmp_path: Path) -> None:
        command = (sys.executable, "-c", "import sys\nsys.stdout.buffer.write(sys.stdin.buffer.read())")
        source = tmp_path / "input"
        source.write_bytes(b"caller.py")

        with os.fdopen(os.dup(0), "rb") as saved, source.open("rb") as stream:
            os.dup2(stream.fileno(), 0)
            try:
                result = run_file_selector(FileSelectorName("changes"), command)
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
        result = run_file_selector(FileSelectorName("changes"), (sys.executable, "-c", script))

        assert result.unwrap() == {"@/src/file", "@/other"}
        assert capfd.readouterr() == ("", "")

    @pytest.mark.parametrize(
        ("command", "cause"),
        [(("./missing",), FileNotFoundError), ((sys.executable, "bad\x00argument"), ValueError)],
    )
    def test_reports_start_failure_with_cause(self, command: FileSelectorDefinition, cause: type[Exception]) -> None:
        (error,) = run_file_selector(FileSelectorName("changes"), command).unwrap_err()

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
        result = run_file_selector(FileSelectorName("branch"), (sys.executable, "-c", script))

        assert result.unwrap_err() == [
            errors.FileSelectorFailed(scope=("file selector `branch`",), returncode=7, stderr=" failed \ufffd \r\n")
        ]

    def test_reports_invalid_path_in_selector_scope(self) -> None:
        command = (sys.executable, "-c", "print('first\\n../bad')")

        assert run_file_selector(FileSelectorName("branch"), command).unwrap_err() == [
            errors.InvalidSelectedPath(scope=("file selector `branch`",), line=2, path="../bad")
        ]

    def test_reports_invalid_encoding_in_selector_scope(self) -> None:
        command = (sys.executable, "-c", "import sys\nsys.stdout.buffer.write(b'file\\n\\xff')")

        (error,) = run_file_selector(FileSelectorName("branch"), command).unwrap_err()

        assert isinstance(error, errors.InvalidPathEncoding)
        assert error.scope == ("file selector `branch`",)
        assert error.line == 2
        assert isinstance(error.cause, UnicodeDecodeError)
