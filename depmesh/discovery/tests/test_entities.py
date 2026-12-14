from __future__ import annotations

import pydantic
import pytest

from depmesh.discovery.entities import QueryResult, Rule
from depmesh.domain.entities import ArtifactId, Dependency, FileState, RelationId
from depmesh.filesets.tests.make import reference


class TestRule:
    @pytest.mark.parametrize("relation", [None, " tested_by "])
    def test_model_validate__rejects_invalid_relation_reference(self, relation: str | None) -> None:
        with pytest.raises(pydantic.ValidationError):
            Rule.model_validate({"relation": relation, "source": reference("source"), "target": reference("target")})


class TestQueryResult:
    def test_grouped_by_relation_id__deduplicates_and_orders_dependencies(self) -> None:
        relation_id = RelationId("tests")
        first = Dependency(relation=relation_id, artifact=ArtifactId("@/tests/test_a.py"), state=FileState.missing)
        second = Dependency(relation=relation_id, artifact=ArtifactId("@/tests/test_b.py"), state=FileState.present)
        result = QueryResult(dependencies=(second, first, first))

        assert result.grouped_by_relation_id() == {relation_id: [first, second]}
