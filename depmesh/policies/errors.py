from __future__ import annotations

from typing import Annotated, ClassVar

import pydantic
from llm_tool_cli.core.entities import ExitCode

from depmesh.core import errors as core_errors
from depmesh.domain.entities import FilesetName, RelationId
from depmesh.policies.entities import PolicyName, TaskStatus

DiagnosticStatus = Annotated[TaskStatus, pydantic.PlainSerializer(core_errors.diagnostic_text, when_used="json")]


class EnvironmentError(core_errors.EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.configuration_error
    code: str = "policy_error"


class UnknownRelation(EnvironmentError):
    code: str = "unknown_policy_relation"
    message: str = "unknown relation `{error.relation}`"
    ways_to_fix: list[str] = ["Set relation to the canonical or reverse ID of a declared relation."]
    relation: RelationId


class UnknownPolicyStatus(EnvironmentError):
    code: str = "unknown_policy_status"
    message: str = "unknown status {error.status!r}"
    ways_to_fix: list[str] = ["Define the status in the top-level [statuses] table or use an existing status name."]
    status: DiagnosticStatus


class UnknownPrerequisite(EnvironmentError):
    code: str = "unknown_policy_prerequisite"
    message: str = "unknown prerequisite policy `{error.prerequisite}`"
    ways_to_fix: list[str] = ["Declare the referenced policy or use an existing policy name in prerequisites."]
    prerequisite: PolicyName


class SelfPrerequisite(EnvironmentError):
    code: str = "policy_self_prerequisite"
    message: str = "a policy cannot list itself as a prerequisite"
    ways_to_fix: list[str] = ["Remove the policy's own name from prerequisites."]


class UnknownPolicyFileset(EnvironmentError):
    code: str = "unknown_policy_fileset"
    message: str = "unknown fileset `{error.fileset}`"
    ways_to_fix: list[str] = ["Set files to a declared fileset name or omit it for unrestricted selection."]
    fileset: FilesetName


class UnknownPolicy(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.invalid_arguments
    code: str = "unknown_policy"
    message: str = "unknown policy `{error.policy}`"
    ways_to_fix: list[str] = ["Choose a policy declared in the `policies` table."]
    policy: PolicyName


class UnknownRelationFilter(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.invalid_arguments
    code: str = "unknown_policy_relation_filter"
    message: str = "unknown relation `{error.relation}` in policy filter"
    ways_to_fix: list[str] = ["Choose either ID of a relation listed by `depmesh relations`."]
    relation: RelationId
