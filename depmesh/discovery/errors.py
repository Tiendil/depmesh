from __future__ import annotations

from typing import ClassVar

from llm_tool_cli.core.entities import ExitCode

from depmesh.core import errors as core_errors
from depmesh.domain.entities import RelationId
from depmesh.filesets.entities import BindingName


class EnvironmentError(core_errors.EnvironmentError):
    code: str = "query_error"


class UnknownRelationFilter(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.invalid_arguments
    code: str = "unknown_relation"
    message: str = "unknown relation `{error.relation}`"
    ways_to_fix: list[str] = ["Run `depmesh relations` to list relation IDs and directions."]
    relation: str


class DuplicateRelationId(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.configuration_error
    code: str = "duplicate_relation_id"
    message: str = "duplicate relation id `{error.relation}`"
    ways_to_fix: list[str] = ["Assign a unique id to every canonical and reverse relation direction."]
    relation: RelationId


class RuleBindingsMismatch(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.configuration_error
    code: str = "rule_bindings_mismatch"
    message: str = (
        "rule endpoints must guarantee the same bindings; "
        "source only: {error.source_only}, target only: {error.target_only}"
    )
    ways_to_fix: list[str] = ["Supply the same binding names in both rule endpoints."]
    source_only: tuple[BindingName, ...]
    target_only: tuple[BindingName, ...]
