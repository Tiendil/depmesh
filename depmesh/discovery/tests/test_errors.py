from __future__ import annotations

from llm_tool_cli.core.entities import ExitCode

from depmesh.discovery import errors
from depmesh.domain.entities import RelationId
from depmesh.filesets.entities import BindingName


class TestUnknownRelationFilter:
    def test_as_record__uses_stable_code_and_relation_detail(self) -> None:
        error = errors.UnknownRelationFilter(relation=RelationId("missing"))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        assert "depmesh relations" in " ".join(error.ways_to_fix)

        assert error.as_record() == {
            "type": "error",
            "code": "unknown_relation",
            "message": "unknown relation `missing`",
            "relation": "missing",
        }


class TestDuplicateRelationId:
    def test_as_record__identifies_duplicate_direction_id(self) -> None:
        error = errors.DuplicateRelationId(scope=("relation `tested_by`",), relation=RelationId("tests"))

        assert error.cli_exit_code == ExitCode.configuration_error
        assert error.as_record() == {
            "type": "error",
            "code": "duplicate_relation_id",
            "message": "duplicate relation id `tests`",
            "relation": "tests",
            "scope": ["relation `tested_by`"],
        }


class TestRuleBindingsMismatch:
    def test_as_record__identifies_missing_bindings_by_endpoint(self) -> None:
        error = errors.RuleBindingsMismatch(
            scope=("rule `a[x=$A, y=$B] => b[z=$C]` (`tested_by`)",),
            source_only=(BindingName("A"), BindingName("B")),
            target_only=(BindingName("C"),),
        )

        assert error.cli_exit_code == ExitCode.configuration_error
        record = error.as_record()
        assert record["code"] == "rule_bindings_mismatch"
        assert record["scope"] == ["rule `a[x=$A, y=$B] => b[z=$C]` (`tested_by`)"]
        assert record["source_only"] == ["A", "B"]
        assert record["target_only"] == ["C"]
        assert "source only: ('A', 'B')" in error.format_message()
        assert "target only: ('C',)" in error.format_message()
