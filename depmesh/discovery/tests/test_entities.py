from __future__ import annotations

import pydantic
import pytest

from depmesh.discovery.entities import DependencyRuleConfig, QueryResult, Rule, compile_dependency_rule
from depmesh.discovery.predicates.glob import GlobPredicate
from depmesh.discovery.sources.list import ListSource
from depmesh.domain.entities import ArtifactId, Dependency, RelationId
from depmesh.filesets.tests.make import reference


class TestRule:
    @pytest.mark.parametrize("relation", [None, 42, True, b"tested_by", "", "invalid-id"])
    def test_rejects_invalid_relation_reference(self, relation: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Rule.model_validate({"relation": relation, "source": reference("source"), "target": reference("target")})


class TestDependencyRuleConfig:
    @pytest.mark.parametrize(
        "output",
        [
            {"type": "list", "artifacts": ["@/tests/test_{module}.py"]},
            {"type": "list", "artifacts": ["@/tests/{module?}/test.py"]},
            {"type": "command", "command": "printf '@/tests/test_{module?}.py'"},
            {
                "type": "filter",
                "source": {"type": "files"},
                "predicate": {"type": "regex", "pattern": "^@/tests/test_{module?}"},
            },
        ],
    )
    def test_validate_templates__accepts_output_variables_from_input_predicate(
        self, output: dict[str, object]
    ) -> None:
        rule = DependencyRuleConfig.model_validate(
            {
                "relation": "tests",
                "input": {"type": "glob", "pattern": "@/src/{*module}.py"},
                "output": output,
            }
        )

        assert rule.relation == RelationId("tests")

    @pytest.mark.parametrize(
        "output",
        [
            {"type": "list", "artifacts": ["@/tests/test_{missing}.py"]},
            {"type": "list", "artifacts": ["@/tests/{missing?}/test.py"]},
            {"type": "command", "command": "printf '{missing?}'"},
            {
                "type": "filter",
                "source": {"type": "files"},
                "predicate": {"type": "regex", "pattern": "^{missing?}"},
            },
        ],
    )
    def test_validate_templates__rejects_unknown_output_variable(self, output: dict[str, object]) -> None:
        with pytest.raises(ValueError, match="output source references capture `missing`"):
            DependencyRuleConfig.model_validate(
                {
                    "relation": "tests",
                    "input": {"type": "glob", "pattern": "@/src/{*module}.py"},
                    "output": output,
                }
            )

    def test_validate_templates__requires_optional_capture_in_every_input_branch(self) -> None:
        with pytest.raises(ValueError, match="output source references capture `package`"):
            DependencyRuleConfig.model_validate(
                {
                    "relation": "tests",
                    "input": {
                        "type": "any",
                        "items": [
                            {"type": "glob", "pattern": "@/src/{**package}/{*module}.py"},
                            {"type": "glob", "pattern": "@/scripts/{*module}.py"},
                        ],
                    },
                    "output": {"type": "files", "pattern": "@/tests/{package?}/test_{module}.py"},
                }
            )

    def test_validate_templates__rejects_optional_reference_in_input(self) -> None:
        with pytest.raises(ValueError, match="input predicate references unknown capture `package`"):
            DependencyRuleConfig.model_validate(
                {
                    "relation": "tests",
                    "input": {"type": "glob", "pattern": "@/src/{package?}/{*module}.py"},
                    "output": {"type": "list", "artifacts": ["@/tests/test.py"]},
                }
            )


class TestCompileDependencyRule:
    def test_compiles_runtime_predicate_and_output_source(self) -> None:
        config = DependencyRuleConfig.model_validate(
            {
                "relation": "tests",
                "input": {"type": "glob", "pattern": "@/src/{*module}.py"},
                "output": {"type": "list", "artifacts": ["@/tests/test_{module}.py"]},
            }
        )

        rule = compile_dependency_rule(config)

        assert rule.relation == RelationId("tests")
        assert isinstance(rule.input_predicate, GlobPredicate)
        assert isinstance(rule.output_source, ListSource)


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
