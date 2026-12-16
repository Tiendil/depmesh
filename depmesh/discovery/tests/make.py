from __future__ import annotations

from depmesh.discovery.entities import Relation, Rule, RuleExpressionText
from depmesh.domain.entities import RelationId
from depmesh.filesets import SelectionExpression


def make_relation(canonical: str = "tested_by", reverse: str = "tests", *, rules: tuple[Rule, ...] = ()) -> Relation:
    return Relation(id=RelationId(canonical), reverse_id=RelationId(reverse), rules=rules)


def make_rule(
    source: SelectionExpression,
    target: SelectionExpression,
    *,
    expression: str = "source => target",
) -> Rule:
    return Rule(expression=RuleExpressionText(expression), source=source, target=target)
