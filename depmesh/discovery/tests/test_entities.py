from __future__ import annotations

import pydantic
import pytest

from depmesh.discovery.entities import QueryResult, Rule
from depmesh.domain.entities import ArtifactId, Dependency, RelationId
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
        result = QueryResult(
            dependencies=(
                Dependency(relation=RelationId("tests"), dependency=ArtifactId("@/tests/test_b.py")),
                Dependency(relation=RelationId("tests"), dependency=ArtifactId("@/tests/test_a.py")),
                Dependency(relation=RelationId("tests"), dependency=ArtifactId("@/tests/test_a.py")),
            )
        )

        assert result.grouped() == {
            RelationId("tests"): [ArtifactId("@/tests/test_a.py"), ArtifactId("@/tests/test_b.py")]
        }
