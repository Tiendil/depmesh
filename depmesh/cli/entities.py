from __future__ import annotations

from typing import Annotated

import typer

from depmesh.domain.entities import ArtifactId


def _parse_artifact(value: str) -> ArtifactId:
    return ArtifactId(value)


ArtifactsArgument = Annotated[
    list[ArtifactId],
    typer.Argument(
        metavar="ARTIFACT",
        parser=_parse_artifact,
    ),
]

RelationOption = Annotated[
    list[str] | None,
    typer.Option(
        "-r",
        "--relation",
    ),
]
