"""Pydantic inputs for fileset definitions and relation rules."""

from __future__ import annotations

from typing import Annotated

import pydantic
from llm_tool_cli.core.entities import BaseEntity

from depmesh.discovery.entities import Rule
from depmesh.domain.entities import RelationId
from depmesh.expressions import RuleExpressionInput, SelectionInput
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
    expression: RuleExpressionInput

    def to_rule(self) -> Rule:
        source, target = self.expression
        return Rule(relation=self.relation, source=source, target=target)


type RuleInput = Annotated[
    Rule,
    pydantic.ValidateAs(_RuleTable, _RuleTable.to_rule),
    pydantic.WrapValidator(lambda value, handler: value if isinstance(value, Rule) else handler(value)),
]
