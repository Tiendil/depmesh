import subprocess  # noqa: S404
import sys
from datetime import timedelta
from pathlib import Path

import pydantic
import pytest
from pytest_mock import MockerFixture

from depmesh.core.commands import CommandArguments, CommandOutput, run_command
from depmesh.core.errors import CommandStartFailed, CommandTimedOut


class TestValidateCommand:
    @pytest.mark.parametrize("value", [["./tool", "", " spaced "], ("./tool", "", " spaced ")])
    def test_preserves_literal_arguments(self, value: object) -> None:
        assert pydantic.TypeAdapter(CommandArguments).validate_python(value) == ("./tool", "", " spaced ")

    @pytest.mark.parametrize("value", ["tool", [], ["", "tool"], ["tool", 1]])
    def test_requires_an_executable_and_string_arguments(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(CommandArguments).validate_python(value)


class TestCommandOutput:
    def test_stderr_text__replaces_invalid_utf8_and_preserves_whitespace(self) -> None:
        output = CommandOutput(stdout=b"", stderr=" café ".encode("utf-8") + b"\xff\r\n", returncode=1)

        assert output.stderr_text == " café \ufffd\r\n"


class TestRunCommand:
    def test_preserves_both_byte_streams_and_the_return_code_on_nonzero_exit(self, tmp_path: Path) -> None:
        script = tmp_path / "read input.py"
        script.write_text(
            "import sys\n"
            "sys.stdout.buffer.write(sys.stdin.buffer.read())\n"
            "sys.stderr.buffer.write(b'\\xfe\\r\\n')\n"
            "sys.exit(7)"
        )

        result = run_command((sys.executable, script.name), cwd=tmp_path, stdin=b"\xff\0", timeout=None)

        assert result.unwrap() == CommandOutput(stdout=b"\xff\0", stderr=b"\xfe\r\n", returncode=7)

    @pytest.mark.parametrize(("stdin", "expected"), [(None, b"null"), (b"", b"pipe")])
    def test_distinguishes_disconnected_input_from_an_empty_request(
        self, tmp_path: Path, stdin: bytes | None, expected: bytes
    ) -> None:
        script = "import os, sys\nsys.stdout.write('null' if os.path.samefile(0, os.devnull) else 'pipe')"

        result = run_command((sys.executable, "-c", script), cwd=tmp_path, stdin=stdin, timeout=timedelta(seconds=5))

        assert result.unwrap() == CommandOutput(stdout=expected, stderr=b"", returncode=0)

    @pytest.mark.parametrize(("program", "cause"), [("./missing", FileNotFoundError), ("bad\x00path", ValueError)])
    def test_preserves_the_start_failure(self, tmp_path: Path, program: str, cause: type[Exception]) -> None:
        (error,) = run_command((program,), cwd=tmp_path, stdin=None, timeout=None).unwrap_err()

        assert isinstance(error, CommandStartFailed)
        assert isinstance(error.cause, cause)
        assert error.reason == str(error.cause)

    def test_kills_the_process_and_preserves_the_timeout(self, tmp_path: Path, mocker: MockerFixture) -> None:
        process = mocker.patch("depmesh.core.commands.subprocess.Popen", autospec=True).return_value
        process.__enter__.return_value = process
        expired = subprocess.TimeoutExpired("tool", 1)
        process.communicate.side_effect = expired
        timeout = timedelta(seconds=1)

        (error,) = run_command(("tool",), cwd=tmp_path, stdin=b"request", timeout=timeout).unwrap_err()

        assert isinstance(error, CommandTimedOut)
        assert error.timeout == timeout
        assert error.cause is expired
        process.kill.assert_called_once_with()
        process.__exit__.assert_called_once()

    def test_kills_the_process_and_propagates_interruption(self, tmp_path: Path, mocker: MockerFixture) -> None:
        process = mocker.patch("depmesh.core.commands.subprocess.Popen", autospec=True).return_value
        process.__enter__.return_value = process
        process.communicate.side_effect = KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            run_command(("tool",), cwd=tmp_path, stdin=None, timeout=None)

        process.kill.assert_called_once_with()
        process.__exit__.assert_called_once()
