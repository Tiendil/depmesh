from __future__ import annotations

import pydantic
import pytest

from depmesh.discovery.entities import QueryResult, Relation, Rule, RuleExpressionText
from depmesh.domain.entities import ArtifactId, Dependency, FileState, RelationId
from depmesh.filesets.tests.make import reference


class TestRule:
    def test_diagnostic_label__preserves_the_full_expression_and_canonical_relation(self) -> None:
        text = '  "source"\n    =>    target  '
        rule = Rule(
            expression=RuleExpressionText(text),
            source=reference("source"),
            target=reference("target"),
        )

        assert rule.diagnostic_label(RelationId("tested_by")) == f"rule `{text}` (`tested_by`)"

    @pytest.mark.parametrize("expression", ["", None, b"source => target"])
    def test_model_validate__rejects_invalid_expression_text(self, expression: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Rule.model_validate(
                {
                    "expression": expression,
                    "source": reference("source"),
                    "target": reference("target"),
                }
            )

        (error,) = caught.value.errors()
        assert error["loc"] == ("expression",)


class TestRelation:
    def test_model_validate__preserves_distinct_case_in_direction_ids(self) -> None:
        relation = Relation(id=RelationId("Tests.By-2"), reverse_id=RelationId("tests.By-2"))

        assert relation.id == "Tests.By-2"
        assert relation.reverse_id == "tests.By-2"

    @pytest.mark.parametrize("field", ["id", "reverse_id"])
    def test_model_validate__rejects_padded_direction_id(self, field: str) -> None:
        data = {"id": "tested_by", "reverse_id": "tests"}
        data[field] = f" {data[field]} "

        with pytest.raises(pydantic.ValidationError):
            Relation.model_validate(data)

    def test_model_validate__requires_both_direction_ids(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            Relation.model_validate({"id": "tested_by"})

    def test_model_validate__allows_omitted_descriptions(self) -> None:
        relation = Relation(id=RelationId("tested_by"), reverse_id=RelationId("tests"))

        assert relation.description is None
        assert relation.reverse_description is None

    def test_model_validate__accepts_independent_nonempty_descriptions(self) -> None:
        relation = Relation.model_validate(
            {
                "id": "tested_by",
                "reverse_id": "tests",
                "description": " Tests that verify the artifact.",
                "reverse_description": "Artifacts verified by the test. ",
            }
        )

        assert relation.description == " Tests that verify the artifact."
        assert relation.reverse_description == "Artifacts verified by the test. "

    @pytest.mark.parametrize("field", ["description", "reverse_description"])
    def test_model_validate__rejects_empty_description(self, field: str) -> None:
        data = {"id": "tested_by", "reverse_id": "tests"}
        data[field] = ""

        with pytest.raises(pydantic.ValidationError):
            Relation.model_validate(data)


class TestQueryResult:
    @pytest.fixture
    def ordered(self) -> tuple[Dependency, ...]:
        first = Dependency(relation=RelationId("tested_by"), artifact=ArtifactId("@/a.py"), state=FileState.missing)
        second = first.replace(artifact=ArtifactId("@/b.py"), state=FileState.present)
        reverse = first.replace(relation=RelationId("tests"))
        return first, second, reverse

    def test_model_validate__orders_pairs_and_keeps_the_last_state_for_each_pair(
        self, ordered: tuple[Dependency, ...]
    ) -> None:
        first, second, reverse = ordered
        result = QueryResult(dependencies=(reverse, second, first.replace(state=FileState.present), second, first))

        assert result.dependencies == ordered

    def test_grouped_by_relation_id__preserves_relation_and_artifact_order(
        self, ordered: tuple[Dependency, ...]
    ) -> None:
        first, second, reverse = ordered
        result = QueryResult(dependencies=ordered)

        assert list(result.grouped_by_relation_id().items()) == [
            (first.relation, [first, second]),
            (reverse.relation, [reverse]),
        ]
