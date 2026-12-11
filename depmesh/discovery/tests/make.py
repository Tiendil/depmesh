from __future__ import annotations

from depmesh.discovery.entities import Rule
from depmesh.domain.entities import RelationId, RelationPair
from depmesh.filesets import SelectionExpression


def make_relation_pair(canonical: str = "tested_by", reverse: str = "tests") -> RelationPair:
    return RelationPair(id=RelationId(canonical), reverse_id=RelationId(reverse))


def make_rule(source: SelectionExpression, target: SelectionExpression, relation: str = "tested_by") -> Rule:
    return Rule(relation=RelationId(relation), source=source, target=target)
