from __future__ import annotations

import sys

import pydantic
import pytest

from depmesh.filesets import CommandSelection, errors
from depmesh.filesets.selections.command import CommandInput


class TestCommandInput:
    @pytest.mark.parametrize("command", [["tool"], [" ", "", " --arg ", "--arg", "--arg"]])
    def test_selection__preserves_each_command_item(self, command: list[str]) -> None:
        source = CommandInput.model_validate({"command": command})

        assert source.selection() == CommandSelection(command=tuple(command))

    @pytest.mark.parametrize("command", ["tool --arg", {"command": "tool"}, {"tool"}, None, [], ["", "arg"]])
    def test_model_validate__requires_an_array_with_an_executable(self, command: object) -> None:
        with pytest.raises(pydantic.ValidationError) as failure:
            CommandInput.model_validate({"command": command})

        (error,) = failure.value.errors()
        assert error["loc"] == ("command",)

    @pytest.mark.parametrize(("command", "position"), [([42], 0), (["tool", False], 1), (["tool", b"raw"], 1)])
    def test_model_validate__requires_string_items(self, command: list[object], position: int) -> None:
        with pytest.raises(pydantic.ValidationError) as failure:
            CommandInput.model_validate({"command": command})

        (error,) = failure.value.errors()
        assert error["loc"] == ("command", position)


@pytest.mark.usefixtures("project_settings")
class TestCommandSelection:
    def test_load_paths__uses_literal_arguments_and_normalizes_output_lines(self) -> None:
        command = (sys.executable, "-c", "import sys\nprint(sys.argv[1])\nprint('@/second')", "first file")
        selection = CommandSelection(command=command)

        assert selection.load_paths().unwrap() == {"@/first file", "@/second"}

    def test_load_paths__rejects_the_whole_list_on_an_invalid_path(self) -> None:
        command = (sys.executable, "-c", "print('first\\n../bad')")
        selection = CommandSelection(command=command)

        assert selection.load_paths().unwrap_err() == [errors.InvalidSelectedPath(line=2, path="../bad")]

    def test_load_paths__preserves_the_line_and_cause_of_invalid_encoding(self) -> None:
        command = (sys.executable, "-c", "import sys\nsys.stdout.buffer.write(b'file\\n\\xff')")
        selection = CommandSelection(command=command)

        (error,) = selection.load_paths().unwrap_err()

        assert isinstance(error, errors.InvalidPathEncoding)
        assert error.line == 2
        assert isinstance(error.cause, UnicodeDecodeError)
