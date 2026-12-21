from __future__ import annotations

from typing import Annotated

import typer

from depmesh.domain.entities import ArtifactId, RelationId


def _parse_artifact(value: str) -> ArtifactId:
    return ArtifactId(value)


def _parse_relation_id(value: str) -> RelationId:
    result = RelationId.parse(value)
    if result.is_err():
        (error,) = result.unwrap_err()
        raise typer.BadParameter(error.format_message())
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
        parser=_parse_relation_id,
        help="Query a relation ID in either direction. Repeat to select multiple IDs.",
    ),
]
