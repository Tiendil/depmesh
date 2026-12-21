from __future__ import annotations

from typing import ClassVar

from llm_tool_cli.core.entities import ExitCode

from depmesh.core import errors as core_errors
from depmesh.domain.entities import RelationId


class EnvironmentError(core_errors.EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.configuration_error
    code: str = "check_error"


class UnknownRelation(EnvironmentError):
    code: str = "unknown_check_relation"
    message: str = "unknown relation `{error.relation}`"
    ways_to_fix: list[str] = ["Set relation to the canonical or reverse ID of a declared relation."]
    relation: RelationId
