from __future__ import annotations

from depmesh.discovery.entities import Relation, Rule, RuleExpressionText
from depmesh.domain.entities import RelationId
from depmesh.filesets import SelectionExpression


def make_relation(canonical: str = "tested_by", reverse: str = "tests", *, rules: tuple[Rule, ...] = ()) -> Relation:
    """Build the tested_by/tests relation without rules unless the test supplies them."""
    return Relation(
        id=RelationId(canonical),
        reverse_id=RelationId(reverse),
        description=None,
        reverse_description=None,
        rules=rules,
    )


def make_rule(
    source: SelectionExpression,
    target: SelectionExpression,
    *,
    expression: str = "source => target",
) -> Rule:
    """Use a sample expression when the test only needs the compiled endpoints."""
    return Rule(expression=RuleExpressionText(expression), source=source, target=target)
