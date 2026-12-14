from __future__ import annotations

from collections.abc import Iterator, Mapping
from enum import StrEnum
from functools import cached_property
from typing import Annotated, Literal

import pydantic
from llm_tool_cli.config import BaseConfig
from llm_tool_cli.core.entities import BaseEntity

from depmesh.discovery import validate_relations
from depmesh.discovery.entities import Relation, Rule, RuleExpressionText
from depmesh.domain.entities import RelationDescription, RelationDirection, RelationId
from depmesh.expressions import RuleExpressionInput, SelectionInput
from depmesh.filesets import (
    FilesetCatalog,
    FilesetDefinition,
    PropertyDefinitions,
    SelectionExpression,
    validate_catalog,
    validate_fixed_groups,
    validate_physical_selectors,
)
from depmesh.filesets.entities import FilesetName, SelectionLocation, SelectionOwner, fileset_owner


class RuleEndpoint(StrEnum):
    source = "source"
    target = "target"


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


class RelationInput(BaseEntity):
    reverse_id: RelationId
    description: RelationDescription | None = None
    reverse_description: RelationDescription | None = None
    rules: tuple[RuleExpressionInput, ...] = ()

    @pydantic.field_validator("rules", mode="wrap")
    @classmethod
    def validate_rules(
        cls, value: object, handler: pydantic.ValidatorFunctionWrapHandler
    ) -> tuple[RuleExpressionInput, ...]:
        """Keep each parser error at the rules field without an array index."""
        try:
            rules: tuple[RuleExpressionInput, ...] = handler(value)
        except pydantic.ValidationError as error:
            raise pydantic.ValidationError.from_exception_data(
                error.title,
                [
                    {"type": issue["type"], "input": issue["input"], "ctx": issue.get("ctx", {})}
                    for issue in error.errors()
                ],
            ) from error
        return rules

    def to_relation(self, relation_id: RelationId) -> Relation:
        return Relation(
            id=relation_id,
            reverse_id=self.reverse_id,
            description=self.description,
            reverse_description=self.reverse_description,
            rules=tuple(
                Rule(expression=RuleExpressionText(text), source=source, target=target)
                for text, source, target in self.rules
            ),
        )


class Config(BaseConfig[Literal[2]]):
    filesets: Mapping[FilesetName, FilesetInput] = pydantic.Field(default_factory=dict)
    relations: Mapping[RelationId, RelationInput] = pydantic.Field(default_factory=dict)

    @cached_property
    def declared_relations(self) -> tuple[Relation, ...]:
        return tuple(table.to_relation(name) for name, table in self.relations.items())

    @pydantic.model_validator(mode="after")
    def validate_references(self) -> Config:
        catalog = FilesetCatalog(definitions=self.filesets)
        validation = validate_catalog(catalog)
        if validation.is_ok():
            validation = validate_relations(catalog, self.declared_relations)
        if validation.is_ok():
            validation = validate_physical_selectors(catalog)
        if validation.is_ok():
            validation = validate_fixed_groups(self._selection_roots())
        if validation.is_err():
            messages = [" > ".join((*error.scope, error.format_message())) for error in validation.unwrap_err()]
            raise ValueError("\n".join(messages))
        return self

    def _selection_roots(self) -> Iterator[tuple[SelectionExpression, SelectionLocation]]:
        """Locate every fileset definition and rule endpoint in declaration order."""
        for name, definition in self.filesets.items():
            yield definition.selection, SelectionLocation(fileset_owner(name))
        for relation in self.declared_relations:
            for rule in relation.rules:
                label = rule.diagnostic_label(relation.id)
                for side, selection in ((RuleEndpoint.source, rule.source), (RuleEndpoint.target, rule.target)):
                    yield selection, SelectionLocation(SelectionOwner(f"{label} > {side}"))


class Workspace(BaseEntity):
    catalog: FilesetCatalog
    relations: tuple[Relation, ...]

    @cached_property
    def directions_by_id(self) -> dict[RelationId, RelationDirection]:
        return {
            relation_id: RelationDirection(id=relation_id, description=description)
            for relation in self.relations
            for relation_id, description in (
                (relation.id, relation.description),
                (relation.reverse_id, relation.reverse_description),
            )
        }
