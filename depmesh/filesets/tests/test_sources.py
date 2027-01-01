from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from llm_tool_cli.subprocesses import CommandArguments

from depmesh.filesets import errors, parse_selected_paths
from depmesh.filesets.sources import SourceResult, load_command_paths


@pytest.mark.usefixtures("project_settings")
class TestLoadCommandPaths:
    def test_runs_in_configuration_root_with_literal_arguments(self, tmp_path: Path) -> None:
        script = tmp_path / "list files.py"
        script.write_text('import sys\nprint("|".join(sys.argv[1:]))\n')
        command = (sys.executable, script.name, " a b ", "", "$HOME", "*.py")

        assert load_command_paths(command, parse_selected_paths).unwrap() == {"@/ a b ||$HOME|*.py"}

    def test_leaves_caller_input_unread_and_accepts_empty_output(self, tmp_path: Path) -> None:
        command = (sys.executable, "-c", "import sys\nsys.stdout.buffer.write(sys.stdin.buffer.read())")
        source = tmp_path / "input"
        source.write_bytes(b"caller.py")

        with os.fdopen(os.dup(0), "rb") as saved, source.open("rb") as stream:
            os.dup2(stream.fileno(), 0)
            try:
                result = load_command_paths(command, parse_selected_paths)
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
        result = load_command_paths((sys.executable, "-c", script), parse_selected_paths)

        assert result.unwrap() == {"@/src/file", "@/other"}
        assert capfd.readouterr() == ("", "")

    @pytest.mark.parametrize(
        ("command", "cause"),
        [(("./missing",), FileNotFoundError), ((sys.executable, "bad\x00argument"), ValueError)],
    )
    def test_reports_start_failure_with_cause(self, command: CommandArguments, cause: type[Exception]) -> None:
        (error,) = load_command_paths(command, parse_selected_paths).unwrap_err()

        assert isinstance(error, errors.FilesetCommandStartFailed)
        assert isinstance(error.cause, cause)
        assert error.reason

    def test_reports_nonzero_exit_before_parsing_stdout(self) -> None:
        script = (
            "import sys\n"
            "sys.stdout.buffer.write(b'\\xff')\n"
            "sys.stderr.buffer.write(b' failed \\xff \\r\\n')\n"
            "sys.exit(7)"
        )
        result = load_command_paths((sys.executable, "-c", script), parse_selected_paths)

        assert result.unwrap_err() == [errors.FilesetCommandFailed(returncode=7, stderr=" failed \ufffd \r\n")]

    def test_passes_stdout_unchanged_to_the_supplied_parser(self) -> None:
        command = (sys.executable, "-c", r"import sys; sys.stdout.buffer.write(b'one\ntwo\0@/three\0')")

        def parse(data: bytes) -> SourceResult:
            assert data == b"one\ntwo\0@/three\0"
            return parse_selected_paths(b"parsed")

        assert load_command_paths(command, parse).unwrap() == {"@/parsed"}


class TestParseSelectedPaths:
    def test_empty_input_selects_no_files(self) -> None:
        assert parse_selected_paths(b"").unwrap() == frozenset()

    @pytest.mark.parametrize("data", [b"a\nb", b"a\nb\n", b"a\r\nb\r\n", b"a\r\nb\n"])
    def test_accepts_lf_and_crlf_with_optional_final_line_ending(self, data: bytes) -> None:
        assert parse_selected_paths(data).unwrap() == {"@/a", "@/b"}

    def test_normalizes_and_deduplicates_relative_and_root_anchored_paths(self) -> None:
        data = b"src//./app.py\n@/src/lib/../app.py\n@/docs//guide.md\n.\n@/"

        assert parse_selected_paths(data).unwrap() == {"@/src/app.py", "@/docs/guide.md", "@/"}

    @pytest.mark.parametrize("path", ["  ", " \tété à Paris.md ", "@name/file", "~/file", '"a b"', r"a\b"])
    def test_preserves_literal_path_text(self, path: str) -> None:
        assert parse_selected_paths(path.encode()).unwrap() == {f"@/{path}"}

    def test_reports_invalid_utf8_on_its_line(self) -> None:
        (error,) = parse_selected_paths(b"file\r\n@/file\nbad\xff\n").unwrap_err()

        assert isinstance(error, errors.InvalidPathEncoding)
        assert error.line == 3
        assert isinstance(error.cause, UnicodeDecodeError)
        assert "cause" not in error.as_record()

    @pytest.mark.parametrize("path", ["", "a\x00b", "a\rb", "/file", "../file", "@/dir/../../file", "dir/"])
    def test_rejects_the_whole_input_and_preserves_the_invalid_path(self, path: str) -> None:
        data = f"valid\r\n{path}\nother".encode()

        assert parse_selected_paths(data).unwrap_err() == [errors.InvalidSelectedPath(line=2, path=path)]

    @pytest.mark.parametrize(
        ("data", "line", "path"),
        [(b"\n", 1, ""), (b"file\n\n", 2, ""), (b"file\r", 1, "file\r"), (b"../x\n\xff", 1, "../x")],
    )
    def test_reports_the_first_invalid_line(self, data: bytes, line: int, path: str) -> None:
        assert parse_selected_paths(data).unwrap_err() == [errors.InvalidSelectedPath(line=line, path=path)]
