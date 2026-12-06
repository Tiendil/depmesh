from __future__ import annotations

from pathlib import Path

import pytest
from llm_tool_cli.core.result import UnwrapError
from llm_tool_cli.paths import ProjectRootPath
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.discovery.predicates import AnyPredicateConfig, compile_predicate
from depmesh.domain.entities import ArtifactId


class TestAnyPredicate:
    def test_match__propagates_child_error(self, tmp_path: Path) -> None:
        predicate = compile_predicate(
            AnyPredicateConfig.model_validate(
                {"type": "any", "items": [{"type": "one_of", "artifacts": ["../outside.py"]}]}
            )
        )

        with pytest.raises(UnwrapError) as caught:
            predicate.match(ArtifactId("@/a.py"), ProjectRootPath(tmp_path))

        assert caught.value.details["error"] == [InvalidProjectPath(path=str(tmp_path / "../outside.py"))]

    def test_match__returns_first_matching_item_captures(self, tmp_path: Path) -> None:
        predicate = compile_predicate(
            AnyPredicateConfig.model_validate(
                {
                    "type": "any",
                    "items": [
                        {"type": "glob", "pattern": "@/src/{*module}.py"},
                        {"type": "glob", "pattern": "@/lib/{*module}.py"},
                    ],
                }
            )
        )

        assert predicate.match(ArtifactId("@/lib/a.py"), ProjectRootPath(tmp_path)) == {"module": "a"}
