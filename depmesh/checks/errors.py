from __future__ import annotations

from typing import ClassVar

from llm_tool_cli.core.entities import ExitCode

from depmesh.checks.entities import CheckName, FileSelectorName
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


class UnknownPrerequisite(EnvironmentError):
    code: str = "unknown_check_prerequisite"
    message: str = "unknown prerequisite check `{error.prerequisite}`"
    ways_to_fix: list[str] = ["Declare the referenced check or use an existing check name in prerequisites."]
    prerequisite: CheckName


class SelfPrerequisite(EnvironmentError):
    code: str = "check_self_prerequisite"
    message: str = "a check cannot list itself as a prerequisite"
    ways_to_fix: list[str] = ["Remove the check's own name from prerequisites."]


class UnknownFileSelector(EnvironmentError):
    code: str = "unknown_file_selector"
    message: str = "unknown file selector `{error.selector}`"
    ways_to_fix: list[str] = ["Set files to `all` or the name of a declared file selector."]
    selector: FileSelectorName
