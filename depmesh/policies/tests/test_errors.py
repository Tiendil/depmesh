from __future__ import annotations

import pytest
from llm_tool_cli.core.entities import ExitCode

from depmesh.domain.entities import FilesetName, RelationId
from depmesh.policies import errors
from depmesh.policies.entities import PolicyName, TaskStatus


class TestUnknownRelation:
    def test_as_record__identifies_policy_and_undeclared_relation(self) -> None:
        error = errors.UnknownRelation(scope=("policy `coverage`",), relation=RelationId("tests"))

        assert error.cli_exit_code == ExitCode.configuration_error
        assert error.as_record() == {
            "type": "error",
            "code": "unknown_policy_relation",
            "message": "unknown relation `tests`",
            "relation": "tests",
            "scope": ["policy `coverage`"],
        }


class TestUnknownPolicyStatus:
    @pytest.mark.parametrize(("status", "metadata"), [(" Done ", " Done "), ("first\nsecond", '"first\\nsecond"')])
    def test_as_record__identifies_the_policy_and_undeclared_status(self, status: str, metadata: str) -> None:
        error = errors.UnknownPolicyStatus(scope=("policy `audit`",), status=TaskStatus(status))

        assert error.cli_exit_code == ExitCode.configuration_error
        record = error.as_record()
        assert record["code"] == "unknown_policy_status"
        assert record["scope"] == ["policy `audit`"]
        assert record["status"] == metadata
        assert error.status == status
        assert repr(status) in error.format_message()
        assert error.format_message().isprintable()
        assert error.ways_to_fix


class TestUnknownPrerequisite:
    def test_as_record__identifies_policy_and_undeclared_prerequisite(self) -> None:
        error = errors.UnknownPrerequisite(scope=("policy `coverage`",), prerequisite=PolicyName("review"))

        assert error.cli_exit_code == ExitCode.configuration_error
        record = error.as_record()
        assert record["code"] == "unknown_policy_prerequisite"
        assert record["scope"] == ["policy `coverage`"]
        assert record["prerequisite"] == "review"
        assert "`review`" in error.format_message()


class TestSelfPrerequisite:
    def test_as_record__identifies_policy_that_lists_itself(self) -> None:
        error = errors.SelfPrerequisite(scope=("policy `coverage`",))

        assert error.cli_exit_code == ExitCode.configuration_error
        record = error.as_record()
        assert record["code"] == "policy_self_prerequisite"
        assert record["scope"] == ["policy `coverage`"]
        assert "itself" in error.format_message()


class TestUnknownPolicyFileset:
    def test_as_record__identifies_policy_and_undeclared_fileset(self) -> None:
        error = errors.UnknownPolicyFileset(scope=("policy `coverage`",), fileset=FilesetName("feature.Changed-2"))

        assert error.cli_exit_code == ExitCode.configuration_error
        record = error.as_record()
        assert record["code"] == "unknown_policy_fileset"
        assert record["scope"] == ["policy `coverage`"]
        assert record["fileset"] == "feature.Changed-2"
        assert "`feature.Changed-2`" in error.format_message()


class TestUnknownPolicy:
    def test_as_record__identifies_the_requested_policy(self) -> None:
        error = errors.UnknownPolicy(policy=PolicyName("review"))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "unknown_policy"
        assert record["policy"] == "review"
        assert "`review`" in error.format_message()
        assert error.ways_to_fix


class TestUnknownRelationFilter:
    def test_as_record__identifies_the_requested_relation(self) -> None:
        error = errors.UnknownRelationFilter(relation=RelationId("missing"))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "unknown_policy_relation_filter"
        assert record["relation"] == "missing"
        assert "`missing`" in error.format_message()
        assert any("depmesh relations" in hint for hint in error.ways_to_fix)
