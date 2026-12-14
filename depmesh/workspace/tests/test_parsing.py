from __future__ import annotations

from depmesh.discovery.entities import Rule
from depmesh.domain.entities import RelationId
from depmesh.filesets.tests import make
from depmesh.workspace.parsing import _RuleTable


class TestRuleTable:
    def test_to_rule__preserves_relation_and_endpoint_order(self) -> None:
        table = _RuleTable.model_validate({"relation": "links", "expression": "docs => guides"})

        assert table.to_rule() == Rule(
            relation=RelationId("links"), source=make.reference("docs"), target=make.reference("guides")
        )
