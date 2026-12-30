from __future__ import annotations

from datetime import timedelta
from typing import Annotated

import pydantic
import typer
from llm_tool_cli.core.entities import Identifier

from depmesh.domain.entities import ArtifactId, FilesetName, RelationId
from depmesh.policies.entities import (
    ActionRequestId,
    CheckedTaskId,
    EndpointMatch,
    PolicyName,
    PositiveDuration,
    TaskField,
    TaskId,
)

_positive_duration = pydantic.TypeAdapter(PositiveDuration)
_DURATION_HINT = "Use a positive duration such as 1d12h or 2w. The suffix m means minutes and mm means 30-day months."


def _parse_artifact(value: str) -> ArtifactId:
    return ArtifactId(value)


def _parse_action_request_id(value: str) -> ActionRequestId:
    try:
        return ActionRequestId(value)
    except ValueError as error:
        raise typer.BadParameter("Copy the full ID from the current action request, including its suffix.") from error


def _parse_task_id(value: str) -> TaskId:
    try:
        return CheckedTaskId.decode(value)
    except ValueError as error:
        raise typer.BadParameter(
            f"Invalid task ID {value!r}. "
            "Copy the full task ID from `tasks query`, including its suffix (for example, T-42-Q)."
        ) from error


def _parse_status(value: str) -> str:
    if not value:
        raise typer.BadParameter("A status must be nonempty.")
    return value


def _parse_duration(value: str) -> timedelta:
    try:
        return _positive_duration.validate_python(value)
    except pydantic.ValidationError as error:
        reason = error.errors()[0]["msg"].removeprefix("Value error, ")
        raise typer.BadParameter(f"{reason}. {_DURATION_HINT}") from error


def _parse_identifier[T: Identifier](kind: type[T], value: str) -> T:
    result = kind.parse(value)
    if result.is_err():
        (error,) = result.unwrap_err()
        fixes = (fix.format(error=error) for fix in error.ways_to_fix)
        raise typer.BadParameter(" ".join((error.format_message(), *fixes)))
    return result.unwrap()


def fileset_name(value: str) -> FilesetName:
    """Typer uses the parser's name as the argument type in help for filesets members."""
    return _parse_identifier(FilesetName, value)


ArtifactsArgument = Annotated[
    list[ArtifactId],
    typer.Argument(
        metavar="ARTIFACT...",
        parser=_parse_artifact,
        help="One or more paths relative to the current directory or anchored at the project root with @/.",
    ),
]

RelationOption = Annotated[
    list[RelationId] | None,
    typer.Option(
        "-r",
        "--relation",
        metavar="RELATION_ID",
        parser=lambda value: _parse_identifier(RelationId, value),
        help="Select a relation by its canonical or reverse ID. Repeat to select multiple IDs.",
    ),
]

PoliciesArgument = Annotated[
    list[PolicyName],
    typer.Argument(
        metavar="POLICY...",
        parser=lambda value: _parse_identifier(PolicyName, value),
        help="One or more configured policy names, separated by spaces.",
    ),
]

OptionalPoliciesArgument = Annotated[
    list[PolicyName] | None,
    typer.Argument(
        metavar="[POLICY...]",
        parser=lambda value: _parse_identifier(PolicyName, value),
        help="Configured policy names separated by spaces. Use tasks summary to list them.",
    ),
]

ScanOption = Annotated[
    bool,
    typer.Option(
        "--scan",
        help=(
            "Refresh all pairs of the selected policies before processing. "
            "File changes can invalidate tasks and retire requests across policies. "
            "Only selected policies get replacement tasks."
        ),
    ),
]

FilesetArgument = Annotated[
    FilesetName,
    typer.Argument(
        metavar="NAME",
        parser=fileset_name,
        help="Exact name from filesets list.",
    ),
]

FilesetOption = Annotated[
    list[str] | None,
    typer.Option(
        "--fileset",
        metavar="EXPR",
        help=(
            "Select a named fileset or an expression such as '@/src/app.py' or 'changes & @/src/**'. "
            "Globs alone find only existing files. "
            "Use --fileset - to read one UTF-8 path per line from stdin, relative to the configuration root."
        ),
    ),
]

MatchOption = Annotated[
    list[EndpointMatch] | None,
    typer.Option(
        "--match",
        metavar="MODE",
        help=(
            "Requires --fileset. Match the canonical source, target, both or either. "
            "Defaults to each policy's matching mode (either if omitted)."
        ),
    ),
]

ActionRequestIdArgument = Annotated[
    ActionRequestId,
    typer.Argument(metavar="ID", parser=_parse_action_request_id, help="Full ID of the outstanding action request."),
]

NoContinueOption = Annotated[
    bool,
    typer.Option("--no-continue", help="Save the decision without scanning or running more processors."),
]

StatusArgument = Annotated[
    str,
    typer.Argument(metavar="STATUS", callback=_parse_status, help="New status for the task."),
]

ReportOption = Annotated[
    list[str] | None,
    typer.Option(
        "--report",
        metavar="TEXT",
        help=(
            "Supply one report as text or use - for UTF-8 stdin. "
            "Omit to keep existing reports when recording a result. "
            "Marking pending clears reports and disallows this option."
        ),
    ),
]

AllowLateOption = Annotated[
    bool,
    typer.Option(
        "--allow-late",
        help=(
            "Also accept results for obsolete pending tasks. Requires --task and a status other than pending. "
            "Every ID must identify a visible current task or an obsolete pending task."
        ),
    ),
]

AllPoliciesOption = Annotated[
    bool,
    typer.Option(
        "--all",
        help="Select all configured policies. Omit policy names.",
    ),
]

ObsoleteOption = Annotated[
    bool,
    typer.Option(
        "--obsolete",
        help="Select only obsolete tasks, including pending ones. Omit to select current tasks.",
    ),
]

UnconfiguredOption = Annotated[
    bool,
    typer.Option(
        "--unconfigured",
        help="Delete tasks of absent policies, including pending work. Omit all task filters.",
    ),
]

StatusOption = Annotated[
    list[str] | None,
    typer.Option(
        "--status",
        metavar="STATUS",
        parser=_parse_status,
        help="Match an exact stored status, including pending or a removed status. Repeat for alternatives.",
    ),
]

SourceOption = Annotated[
    list[ArtifactId] | None,
    typer.Option(
        "--source", metavar="PATH", parser=_parse_artifact, help="Match the canonical source. Repeat for alternatives."
    ),
]

TargetOption = Annotated[
    list[ArtifactId] | None,
    typer.Option(
        "--target", metavar="PATH", parser=_parse_artifact, help="Match the canonical target. Repeat for alternatives."
    ),
]

TaskOption = Annotated[
    list[TaskId] | None,
    typer.Option(
        "--task",
        metavar="TASK_ID",
        parser=_parse_task_id,
        help="Match a full task ID from tasks query, such as T-42-Q. Repeat for alternatives.",
    ),
]

OlderThanOption = Annotated[
    timedelta | None,
    typer.Option(
        "--older-than",
        metavar="DURATION",
        parser=_parse_duration,
        help=f"Match results whose status or report last changed more than DURATION ago. {_DURATION_HINT}",
    ),
]

FrontierOption = Annotated[
    bool,
    typer.Option(
        "--frontier",
        help="Show which matches can run first, before --limit. Use --status pending to consider only pending work.",
    ),
]

MaxDispatchesOption = Annotated[
    int | None,
    typer.Option(
        "--max-dispatches",
        metavar="N",
        min=1,
        help="Allow at most N transitions. Count each task once per batch, including later transitions.",
    ),
]

SoftStopAfterOption = Annotated[
    timedelta | None,
    typer.Option(
        "--soft-stop-after",
        metavar="DURATION",
        parser=_parse_duration,
        help=(
            "Stop starting new batches after DURATION, including time spent on --scan. "
            f"Wait for active batches to finish and save their valid results. {_DURATION_HINT}"
        ),
    ),
]

JobsOption = Annotated[
    int | None,
    typer.Option(
        "--jobs",
        metavar="N",
        min=1,
        help="Run up to N batches at once. Defaults to jobs in depmesh.toml, or 1 if omitted.",
    ),
]

FieldsOption = Annotated[
    list[str] | None,
    typer.Option(
        "--fields",
        metavar="FIELD,...",
        help=(
            "Supply one comma-separated list of fields to show. Omit for full tasks. "
            f"Choose from {', '.join(TaskField)}."
        ),
    ),
]

OrderByOption = Annotated[
    list[str] | None,
    typer.Option(
        "--order-by",
        metavar="FIELD,...",
        help=(
            "Sort ascending before --limit. Use any fields listed under --fields, even if omitted from the output. "
            "Earlier fields take priority. Task IDs sort numerically and other fields by exact text. "
            "Nulls come last. Ties keep the default order."
        ),
    ),
]

LimitOption = Annotated[
    int | None,
    typer.Option("--limit", metavar="N", min=1, help="Return the first N tasks after selection and ordering."),
]
