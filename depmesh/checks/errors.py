from __future__ import annotations

from typing import ClassVar

from llm_tool_cli.core.entities import ExitCode

from depmesh.checks.entities import CheckName, ModeName
from depmesh.core import errors as core_errors
from depmesh.domain.entities import FilesetName, RelationId


class EnvironmentError(core_errors.EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.configuration_error
    code: str = "check_error"


class UnknownRelation(EnvironmentError):
    code: str = "unknown_check_relation"
    message: str = "unknown relation `{error.relation}`"
    ways_to_fix: list[str] = ["Set relation to the canonical or reverse ID of a declared relation."]
    relation: RelationId


class UnknownPrerequisite(EnvironmentError):
    code: str = "unknown_check_prerequisite"
    message: str = "unknown prerequisite check `{error.prerequisite}`"
    ways_to_fix: list[str] = ["Declare the referenced check or use an existing check name in prerequisites."]
    prerequisite: CheckName


class SelfPrerequisite(EnvironmentError):
    code: str = "check_self_prerequisite"
    message: str = "a check cannot list itself as a prerequisite"
    ways_to_fix: list[str] = ["Remove the check's own name from prerequisites."]


class UnknownCheckFileset(EnvironmentError):
    code: str = "unknown_check_fileset"
    message: str = "unknown fileset `{error.fileset}`"
    ways_to_fix: list[str] = ["Set files to a declared fileset name or omit it for unrestricted selection."]
    fileset: FilesetName


class UnknownCheck(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.invalid_arguments
    code: str = "unknown_check"
    message: str = "unknown check `{error.check}`"
    ways_to_fix: list[str] = ["Choose a check declared in the `checks` table."]
    check: CheckName


class UnknownRelationFilter(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.invalid_arguments
    code: str = "unknown_check_relation_filter"
    message: str = "unknown relation `{error.relation}` in check filter"
    ways_to_fix: list[str] = ["Choose either ID of a relation listed by `depmesh relations`."]
    relation: RelationId


class UnknownMode(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.invalid_arguments
    code: str = "unknown_mode"
    message: str = "no check defines mode `{error.mode}`"
    ways_to_fix: list[str] = ["Use a supported mode or declare this mode on at least one check."]
    mode: ModeName


class MissingCheckMode(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.invalid_arguments
    code: str = "missing_check_mode"
    message: str = "check `{error.check}` has no mode `{error.mode}`"
    ways_to_fix: list[str] = ["Choose a mode shared by all requested checks or request them separately."]
    check: CheckName
    mode: ModeName
