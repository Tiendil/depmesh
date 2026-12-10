"""Named fileset definitions and their catalog."""

from __future__ import annotations

from collections.abc import Mapping

import pydantic
from llm_tool_cli.core.entities import BaseEntity

from depmesh.filesets.entities import FilesetName
from depmesh.filesets.properties import PropertyDefinitions
from depmesh.filesets.selections import SelectionExpression


class FilesetDefinition(BaseEntity):
    selection: SelectionExpression
    properties: PropertyDefinitions = pydantic.Field(default_factory=dict)


class FilesetCatalog(BaseEntity):
    definitions: Mapping[FilesetName, FilesetDefinition] = pydantic.Field(default_factory=dict)
