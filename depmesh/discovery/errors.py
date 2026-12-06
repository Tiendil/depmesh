from __future__ import annotations

from depmesh.core import errors as core_errors
from depmesh.domain.entities import RelationId


class EnvironmentError(core_errors.EnvironmentError):
    code: str = "query_error"


class UnknownRelationFilter(EnvironmentError):
    code: str = "unknown_relation"
    message: str = "unknown relation `{error.relation}`"
    relation: RelationId


class EmptyRequiredCapture(EnvironmentError):
    code: str = "empty_required_capture"
    message: str = "capture `{error.capture}` is empty in template `{error.template}`"
    ways_to_fix: list[str] = [
        "Use an optional reference with `?`, or require a nonempty capture in the input predicate."
    ]
    capture: str
    template: str


class CommandFailed(EnvironmentError):
    code: str = "command_failed"
    message: str = "relation `{error.relation}`: could not execute command `{error.command}`: {error.reason}"
    relation: RelationId
    command: str
    reason: str
