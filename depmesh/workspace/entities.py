from __future__ import annotations

from collections.abc import Mapping
from functools import cached_property
from typing import Literal

import pydantic
from llm_tool_cli.config import BaseConfig
from llm_tool_cli.core.entities import BaseEntity

from depmesh.discovery import validate_relation_rules
from depmesh.discovery.entities import Rule
from depmesh.domain.entities import Relation, RelationId, RelationPair
from depmesh.filesets import FilesetCatalog, validate_catalog, validate_physical_selectors
from depmesh.filesets.entities import FilesetName
from depmesh.workspace.parsing import FilesetInput, RuleInput


class Config(BaseConfig[Literal[2]]):
    relations: tuple[RelationPair, ...] = ()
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
        if validation.is_err():
            messages = [" > ".join((*error.scope, error.format_message())) for error in validation.unwrap_err()]
            raise ValueError("\n".join(messages))
        return self


class Workspace(BaseEntity):
    catalog: FilesetCatalog
    relations: tuple[RelationPair, ...]
    rules: tuple[Rule, ...]

    @cached_property
    def relations_by_id(self) -> dict[RelationId, Relation]:
        return {
            relation_id: Relation(id=relation_id, description=description)
            for pair in self.relations
            for relation_id, description in ((pair.id, pair.description), (pair.reverse_id, pair.reverse_description))
        }
