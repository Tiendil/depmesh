from __future__ import annotations

from datetime import timedelta
from typing import Annotated

import durationpy
import typer
from llm_tool_cli.core.entities import Identifier

from depmesh.checks.entities import CheckName, ModeName
from depmesh.domain.entities import ArtifactId, RelationId

_DURATION_HINT = "Use a positive duration such as 1d12h or 2w. The suffix m means minutes and mm means 30-day months."


def _parse_artifact(value: str) -> ArtifactId:
    return ArtifactId(value)


def _parse_status(value: str) -> str:
    if not value:
        raise typer.BadParameter("A status must be nonempty.")
    return value


def _parse_duration(value: str) -> timedelta:
    try:
        duration = durationpy.from_str(value)
    except durationpy.DurationError as error:
        raise typer.BadParameter(f"{error}. {_DURATION_HINT}") from error
    if duration <= timedelta():
        raise typer.BadParameter("The duration must be positive at microsecond precision.")
    return duration


def _parse_identifier[T: Identifier](kind: type[T], value: str) -> T:
    result = kind.parse(value)
    if result.is_err():
        (error,) = result.unwrap_err()
        fixes = (fix.format(error=error) for fix in error.ways_to_fix)
        raise typer.BadParameter(" ".join((error.format_message(), *fixes)))
    return result.unwrap()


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
        help="Include a named check. Repeat to include multiple checks. Each must support any requested mode.",
    ),
]

ModeOption = Annotated[
    ModeName,
    typer.Option(
        "--mode",
        metavar="NAME",
        parser=lambda value: _parse_identifier(ModeName, value),
        help="Use each participating check's file selection and pair policy for this mode.",
    ),
]

RecordModeOption = Annotated[
    ModeName | None,
    typer.Option(
        "--mode",
        metavar="NAME",
        parser=lambda value: _parse_identifier(ModeName, value),
        help="Run the mode's selectors and match stored endpoints. Omit to include records across modes.",
    ),
]

StatusArgument = Annotated[
    str,
    typer.Argument(metavar="STATUS", parser=_parse_status),
]

ReportOption = Annotated[
    str | None,
    typer.Option(
        "--report",
        metavar="TEXT",
        help="For completed results, omit to keep each report. Supply text or use - to read UTF-8 from stdin.",
    ),
]

AllRecordsOption = Annotated[
    bool,
    typer.Option(
        "--all",
        help="Select all visible records in this scope. Other filters still apply. Cannot be combined with --mode.",
    ),
]

OutdatedOption = Annotated[
    bool,
    typer.Option(
        "--outdated",
        help="Select only obsolete results retained for configured checks. Omit to select current records.",
    ),
]

UnconfiguredOption = Annotated[
    bool,
    typer.Option(
        "--unconfigured",
        help="Use alone to delete all records of checks absent from this configuration, including pending work.",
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
    list[int] | None,
    typer.Option("--record", metavar="RECORD_ID", min=1, help="Match a numeric record_id. Repeat for alternatives."),
]

OlderThanOption = Annotated[
    timedelta | None,
    typer.Option(
        "--older-than",
        metavar="DURATION",
        parser=_parse_duration,
        help=f"Match completed results whose status or report last changed more than DURATION ago. {_DURATION_HINT}",
    ),
]

FrontierOption = Annotated[
    bool,
    typer.Option(
        "--frontier",
        help="Show which matches can run first, before --limit. Use --status pending to consider only pending work.",
    ),
]

LimitOption = Annotated[
    int | None,
    typer.Option("--limit", metavar="N", min=1, help="Return the first N records after selection and ordering."),
]
