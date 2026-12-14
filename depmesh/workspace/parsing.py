"""Pydantic inputs for fileset definitions and relation rules."""

from __future__ import annotations

from typing import Annotated

import pydantic
from llm_tool_cli.core.entities import BaseEntity

from depmesh.discovery.entities import Rule
from depmesh.domain.entities import RelationId
from depmesh.expressions import SelectionInput
from depmesh.filesets import FilesetDefinition, PropertyDefinitions


class _FilesetDescriptor(BaseEntity):
    files: SelectionInput
    properties: PropertyDefinitions = pydantic.Field(default_factory=dict)


type FilesetInput = Annotated[
    FilesetDefinition,
    pydantic.ValidateAs(
        _FilesetDescriptor, lambda value: FilesetDefinition(selection=value.files, properties=value.properties)
    ),
    pydantic.BeforeValidator(lambda value: {"files": value} if isinstance(value, str) else value),
]


class _RuleTable(BaseEntity):
    relation: RelationId
    source: SelectionInput
    target: SelectionInput


type RuleInput = Annotated[
    Rule,
    pydantic.ValidateAs(
        _RuleTable, lambda value: Rule(relation=value.relation, source=value.source, target=value.target)
    ),
    pydantic.WrapValidator(lambda value, handler: value if isinstance(value, Rule) else handler(value)),
]
