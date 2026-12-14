from __future__ import annotations

from collections.abc import Iterator, Mapping
from enum import StrEnum
from functools import cached_property
from typing import Literal

import pydantic
from llm_tool_cli.config import BaseConfig
from llm_tool_cli.core.entities import BaseEntity

from depmesh.discovery import validate_relation_rules
from depmesh.discovery.entities import Rule
from depmesh.domain.entities import Relation, RelationDirection, RelationId
from depmesh.filesets import (
    FilesetCatalog,
    SelectionExpression,
    validate_catalog,
    validate_fixed_groups,
    validate_physical_selectors,
)
from depmesh.filesets.entities import FilesetName, SelectionLocation, SelectionOwner, fileset_owner
from depmesh.workspace.parsing import FilesetInput, RuleInput


class RuleEndpoint(StrEnum):
    source = "source"
    target = "target"


def rule_endpoint_owner(index: int, relation: RelationId, side: RuleEndpoint) -> SelectionOwner:
    return SelectionOwner(f"rule {index} (`{relation}`) > {side}")


class Config(BaseConfig[Literal[2]]):
    relations: tuple[Relation, ...] = ()
    filesets: Mapping[FilesetName, FilesetInput] = pydantic.Field(default_factory=dict)
    rules: tuple[RuleInput, ...] = ()

    @pydantic.model_validator(mode="after")
    def validate_references(self) -> Config:
        catalog = FilesetCatalog(definitions=self.filesets)
        validation = validate_catalog(catalog)
        if validation.is_ok():
            validation = validate_relation_rules(catalog, self.relations, self.rules)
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
        for index, rule in enumerate(self.rules, start=1):
            for side, selection in ((RuleEndpoint.source, rule.source), (RuleEndpoint.target, rule.target)):
                yield selection, SelectionLocation(rule_endpoint_owner(index, rule.relation, side))


class Workspace(BaseEntity):
    catalog: FilesetCatalog
    relations: tuple[Relation, ...]
    rules: tuple[Rule, ...]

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
