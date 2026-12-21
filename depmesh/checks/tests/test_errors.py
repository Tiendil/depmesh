from __future__ import annotations

from llm_tool_cli.core.entities import ExitCode

from depmesh.checks import errors
from depmesh.domain.entities import RelationId


class TestUnknownRelation:
    def test_as_record__identifies_check_and_undeclared_relation(self) -> None:
        error = errors.UnknownRelation(scope=("check `coverage`",), relation=RelationId("tests"))

        assert error.cli_exit_code == ExitCode.configuration_error
        assert error.as_record() == {
            "type": "error",
            "code": "unknown_check_relation",
            "message": "unknown relation `tests`",
            "relation": "tests",
            "scope": ["check `coverage`"],
        }
