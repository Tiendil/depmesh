from __future__ import annotations

from datetime import timedelta
from typing import Annotated

import pydantic
import typer
from llm_tool_cli.core.entities import Identifier

from depmesh.checks.entities import (
    ActionRequestId,
    CheckedRecordId,
    CheckName,
    PairSelectionPolicy,
    PositiveDuration,
    RecordField,
    RecordId,
)
from depmesh.domain.entities import ArtifactId, FilesetName, RelationId

_positive_duration = pydantic.TypeAdapter(PositiveDuration)
_DURATION_HINT = "Use a positive duration such as 1d12h or 2w. The suffix m means minutes and mm means 30-day months."


def _parse_artifact(value: str) -> ArtifactId:
    return ArtifactId(value)


def _parse_action_request_id(value: str) -> ActionRequestId:
    try:
        return ActionRequestId(value)
    except ValueError as error:
        raise typer.BadParameter("Copy the full ID from the current action request, including its suffix.") from error


def _parse_record_id(value: str) -> RecordId:
    try:
        return CheckedRecordId.decode(value)
    except ValueError as error:
        raise typer.BadParameter(
            f"Invalid record ID {value!r}. "
            "Copy the full record ID from `checks query`, including its suffix (for example, CR-42-Q)."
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
        metavar="ARTIFACT",
        parser=_parse_artifact,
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

CheckOption = Annotated[
    list[CheckName] | None,
    typer.Option(
        "--check",
        metavar="NAME",
        parser=lambda value: _parse_identifier(CheckName, value),
        help="Include a named check. Repeat to include multiple checks.",
    ),
]

ScanOption = Annotated[
    bool,
    typer.Option(
        "--scan",
        help=(
            "Refresh all pairs of the selected checks before processing. "
            "File changes can invalidate records and retire requests across checks. "
            "Only selected checks get replacement records."
        ),
    ),
]

RecordArtifactsArgument = Annotated[
    list[ArtifactId] | None,
    typer.Argument(
        metavar="[ARTIFACT]...",
        parser=_parse_artifact,
        help="Select paths relative to the current directory or starting with @/.",
    ),
]

DirectoryOption = Annotated[
    list[ArtifactId] | None,
    typer.Option(
        "--directory",
        metavar="PATH",
        parser=_parse_artifact,
        help="Select stored paths below PATH, including missing files. Use @/ or the current directory.",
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
    list[FilesetName] | None,
    typer.Option(
        "--fileset",
        metavar="NAME",
        parser=fileset_name,
        help=(
            "Select members of one fileset for all checks. See filesets list. "
            "Only checks process limits records to each check's configured fileset by default."
        ),
    ),
]

FilesFromOption = Annotated[
    list[str] | None,
    typer.Option(
        "--files-from",
        metavar="-",
        help="Read one UTF-8 path per line from stdin, relative to the configuration root.",
    ),
]

MatchOption = Annotated[
    list[PairSelectionPolicy] | None,
    typer.Option(
        "--match",
        metavar="POLICY",
        help=(
            "Match selected files against the canonical source, target, both or either. "
            "Defaults to each check's policy (either if omitted)."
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
    typer.Argument(metavar="STATUS", callback=_parse_status, help="New status for the record."),
]

ReportOption = Annotated[
    list[str] | None,
    typer.Option(
        "--report",
        metavar="TEXT",
        help=(
            "Supply text or use - for UTF-8 stdin. "
            "Omit to keep existing reports when recording a result. "
            "Marking pending clears reports and disallows this option."
        ),
    ),
]

IfCurrentOption = Annotated[
    bool,
    typer.Option(
        "--if-current",
        help=(
            "Requires --record. Update only matching current IDs and skip the rest without error. "
            "Run checks scan first to detect file changes."
        ),
    ),
]

AllRecordsOption = Annotated[
    bool,
    typer.Option(
        "--all",
        help="Select all visible records in this scope. Other filters apply. Omit direct file selections.",
    ),
]

OutdatedOption = Annotated[
    bool,
    typer.Option(
        "--outdated",
        help="Select only obsolete records, including pending ones. Omit to select current records.",
    ),
]

UnconfiguredOption = Annotated[
    bool,
    typer.Option(
        "--unconfigured",
        help="Delete records of absent checks, including pending work. Omit all record filters.",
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

RecordOption = Annotated[
    list[RecordId] | None,
    typer.Option(
        "--record",
        metavar="RECORD_ID",
        parser=_parse_record_id,
        help="Match a full record ID from checks query, such as CR-42-Q. Repeat for alternatives.",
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

AtMostOption = Annotated[
    int | None,
    typer.Option("--at-most", metavar="N", min=1, help="Process at most N distinct record IDs across all batches."),
]

MaxDispatchesOption = Annotated[
    int | None,
    typer.Option(
        "--max-dispatches",
        metavar="N",
        min=1,
        help="Allow at most N transitions. Count each record once per batch, including later transitions.",
    ),
]

LaunchWindowOption = Annotated[
    timedelta | None,
    typer.Option(
        "--launch-window",
        metavar="DURATION",
        parser=_parse_duration,
        help=f"Limit new batches from the first dispatch. Active batches finish. {_DURATION_HINT}",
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

ProcessFrontierOption = Annotated[
    bool,
    typer.Option(
        "--frontier", help="Advance only IDs on the initial frontier, including through multiple processors."
    ),
]

FieldsOption = Annotated[
    list[str] | None,
    typer.Option(
        "--fields",
        metavar="FIELD,...",
        help=(
            "Supply one comma-separated list of fields to show. Omit for full records. "
            f"Choose from {', '.join(RecordField)}."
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
            "Earlier fields take priority. Record IDs sort numerically and other fields by exact text. "
            "Nulls come last. Ties keep the default order."
        ),
    ),
]

LimitOption = Annotated[
    int | None,
    typer.Option("--limit", metavar="N", min=1, help="Return the first N records after selection and ordering."),
]
