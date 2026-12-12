"""Pydantic inputs for fileset definitions and relation rules."""

from __future__ import annotations

from typing import Annotated

import pydantic
from llm_tool_cli.core.entities import BaseEntity

from depmesh.discovery.entities import Rule
from depmesh.domain.entities import RelationId
from depmesh.filesets import FilesetDefinition, PropertyDefinitions, SelectionExpression, SelectionInput


class _FilesetDescriptor(BaseEntity):
    files: SelectionInput
    properties: PropertyDefinitions = pydantic.Field(default_factory=dict)


def _fileset_definition(value: _FilesetDescriptor | SelectionExpression) -> FilesetDefinition:
    if isinstance(value, _FilesetDescriptor):
        return FilesetDefinition(selection=value.files, properties=value.properties)
    return FilesetDefinition(selection=value)


type FilesetInput = Annotated[
    FilesetDefinition,
    pydantic.ValidateAs(_FilesetDescriptor | SelectionInput, _fileset_definition),
]


class _RuleTable(BaseEntity):
    relation: RelationId
    source: SelectionInput
    target: SelectionInput


type RuleInput = pydantic.InstanceOf[Rule] | Annotated[
    Rule,
    pydantic.ValidateAs(
        _RuleTable, lambda value: Rule(relation=value.relation, source=value.source, target=value.target)
    ),
]
