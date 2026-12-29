from __future__ import annotations

import pydantic
import pytest

from depmesh.filesets import CommandSelection, FilesetSource, GitSelection, parse_source_input


class TestParseSourceInput:
    @pytest.mark.parametrize(
        ("descriptor", "expected"),
        [
            ({"command": ["tool"]}, CommandSelection(command=("tool",))),
            ({"git": "untracked"}, GitSelection.untracked()),
        ],
    )
    def test_parses_the_declared_source(self, descriptor: dict[str, object], expected: FilesetSource) -> None:
        source = parse_source_input(descriptor)

        assert source is not None
        assert source.selection() == expected

    def test_reports_git_as_an_extra_field_when_a_command_is_present(self) -> None:
        with pytest.raises(pydantic.ValidationError) as failure:
            parse_source_input({"git": "untracked", "command": ["tool"]})

        (error,) = failure.value.errors()
        assert error["loc"] == ("git",)
        assert error["type"] == "extra_forbidden"

    def test_leaves_expression_fields_to_the_caller(self) -> None:
        assert parse_source_input({"files": "@/src/*.py"}) is None
