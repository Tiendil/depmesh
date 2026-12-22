from __future__ import annotations

from typing import Annotated

import typer
from llm_tool_cli.core.entities import Identifier

from depmesh.checks.entities import CheckName, ModeName
from depmesh.domain.entities import ArtifactId, RelationId


def _parse_artifact(value: str) -> ArtifactId:
    return ArtifactId(value)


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
        help="Include a named check. Repeat to include multiple checks. Each must support the requested mode.",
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
