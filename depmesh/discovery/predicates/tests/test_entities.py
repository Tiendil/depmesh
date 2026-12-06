from __future__ import annotations

from depmesh.discovery.artifacts import CaptureName
from depmesh.discovery.predicates import NotPredicateConfig


class TestNotPredicateConfig:
    def test_variables__exposes_child_template_variables(self) -> None:
        predicate = NotPredicateConfig.model_validate(
            {"type": "not", "item": {"type": "glob", "pattern": "@/src/{package}/{*module}.py"}}
        )

        assert predicate.variables() == {CaptureName("package")}
