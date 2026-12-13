from __future__ import annotations

import pydantic
import pytest

from depmesh.discovery.entities import QueryResult, Rule
from depmesh.domain.entities import ArtifactId, Dependency, FileState, RelationId
from depmesh.filesets.tests.make import reference


class TestRule:
    def test_model_validate__trims_relation_reference(self) -> None:
        rule = Rule.model_validate(
            {"relation": " tested_by ", "source": reference("source"), "target": reference("target")}
        )

        assert rule.relation == "tested_by"

    @pytest.mark.parametrize("relation", [None, 42, True, b"tested_by", "", " ", "invalid-id"])
    def test_rejects_invalid_relation_reference(self, relation: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Rule.model_validate({"relation": relation, "source": reference("source"), "target": reference("target")})


class TestQueryResult:
    def test_grouped__deduplicates_and_orders_dependencies(self) -> None:
        relation = RelationId("tests")
        first = Dependency(relation=relation, dependency=ArtifactId("@/tests/test_a.py"), state=FileState.missing)
        second = Dependency(relation=relation, dependency=ArtifactId("@/tests/test_b.py"), state=FileState.present)
        result = QueryResult(dependencies=(second, first, first))

        assert result.grouped() == {relation: [first, second]}
