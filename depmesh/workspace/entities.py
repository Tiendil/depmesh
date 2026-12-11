from __future__ import annotations

from functools import cached_property
from typing import Literal

import pydantic
from llm_tool_cli.config.fields import ConfigVersion
from llm_tool_cli.core.entities import BaseEntity

from depmesh.discovery.entities import DependencyRule, DependencyRuleConfig
from depmesh.domain.entities import (
    Relation,
    RelationId,
)


class RelationConfig(Relation):
    def to_relation(self) -> Relation:
        return Relation(
            id=self.id,
            description=self.description,
        )


class Config(BaseEntity):
    version: ConfigVersion[Literal[1]] = 1
    relations: tuple[RelationConfig, ...] = ()
    rules: tuple[DependencyRuleConfig, ...] = ()

    @pydantic.model_validator(mode="after")
    def validate_references(self) -> "Config":
        seen_ids: set[RelationId] = set()

        for relation in self.relations:
            if relation.id in seen_ids:
                raise ValueError(f"duplicate relation id `{relation.id}`")
            seen_ids.add(relation.id)

        relation_ids = {relation.id for relation in self.relations}
        for rule in self.rules:
            if rule.relation not in relation_ids:
                raise ValueError(f"rule references unknown relation `{rule.relation}`")

        return self


class Workspace(BaseEntity):
    model_config = pydantic.ConfigDict(arbitrary_types_allowed=True)

    relations: tuple[Relation, ...] = ()
    rules: tuple[DependencyRule, ...] = ()

    @cached_property
    def relations_by_id(self) -> dict[RelationId, Relation]:
        return {relation.id: relation for relation in self.relations}
