from typing import Annotated, ClassVar

import pydantic
from llm_tool_cli.core.entities import ExitCode

from depmesh.core import errors as core_errors
from depmesh.policies.entities import ActionRequestId, CheckedTaskId, JsonTaskId, PolicyName, TaskStatus


class EnvironmentError(core_errors.EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.invalid_arguments
    code: str = "task_error"


class _TaskError(EnvironmentError):
    task_id: JsonTaskId

    @property
    def checked_task_id(self) -> CheckedTaskId:
        return CheckedTaskId.build(self.task_id)


class TaskNotCurrent(_TaskError):
    code: str = "task_not_current"
    message: str = "Task {error.checked_task_id} is not eligible for this update."
    ways_to_fix: list[str] = [
        "Check the original ID in the same project and cache with "
        "`depmesh tasks query --task {error.checked_task_id}` "
        "and `depmesh tasks query --outdated --task {error.checked_task_id}`.",
        "Keep the result tied to the ID you assessed. An obsolete task can receive a result only while pending.",
    ]


class StaleTask(_TaskError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.environment_error
    code: str = "stale_task"
    message: str = (
        "Files for task {error.checked_task_id} no longer match the scan. Depmesh skipped this decision "
        "and saved decisions for matching tasks."
    )
    ways_to_fix: list[str] = ["Run `depmesh tasks process` again with `--scan` to refresh the affected pairs."]


class ActionRequestUnavailable(EnvironmentError):
    code: str = "action_request_unavailable"
    message: str = "No current action request matches {error.action_request_id}."
    ways_to_fix: list[str] = [
        "Look for the latest request for this task. Use its configuration file and cache.",
        "If needed, run `depmesh tasks process` with the intended options. "
        "Review any new request before choosing a status.",
    ]
    action_request_id: ActionRequestId


_DiagnosticStatus = Annotated[TaskStatus, pydantic.PlainSerializer(core_errors.diagnostic_text, when_used="json")]


class ActionRequestStatusNotAllowed(EnvironmentError):
    code: str = "action_request_status_not_allowed"
    message: str = "Action request {error.action_request_id} does not allow status {error.status!r}."
    ways_to_fix: list[str] = ["Choose a status from the current action request's completion commands."]
    action_request_id: ActionRequestId
    status: _DiagnosticStatus


class StatusNotAllowed(EnvironmentError):
    code: str = "status_not_allowed"
    message: str = "Policy `{error.policy}` does not allow status {error.status!r}."
    ways_to_fix: list[str] = [
        "Choose a configured status. For a removed status, restore it or use `tasks mark` to update the task."
    ]
    policy: PolicyName
    status: _DiagnosticStatus
