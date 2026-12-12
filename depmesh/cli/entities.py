from __future__ import annotations

from typing import Annotated

import pydantic
import typer
from llm_tool_cli.core.entities import BaseEntity

from depmesh.domain.entities import ArtifactId, RelationId

_RELATION_ID_ADAPTER: pydantic.TypeAdapter[RelationId] = pydantic.TypeAdapter(
    RelationId, config=BaseEntity.model_config
)


def _parse_artifact(value: str) -> ArtifactId:
    return ArtifactId(value)


def _parse_relation_id(value: str) -> RelationId:
    try:
        return _RELATION_ID_ADAPTER.validate_python(value)
    except pydantic.ValidationError as error:
        raise typer.BadParameter(error.errors()[0]["msg"]) from error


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
        parser=_parse_relation_id,
        help="Query a relation ID in either direction. Repeat to select multiple IDs.",
    ),
]
