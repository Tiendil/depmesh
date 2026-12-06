from __future__ import annotations

from pathlib import Path

import pytest
from llm_tool_cli.core.result import UnwrapError
from llm_tool_cli.paths import ProjectRootPath
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.discovery.predicates import AllPredicateConfig, compile_predicate
from depmesh.domain.entities import ArtifactId


class TestAllPredicate:
    def test_match__propagates_child_error(self, tmp_path: Path) -> None:
        predicate = compile_predicate(
            AllPredicateConfig.model_validate(
                {"type": "all", "items": [{"type": "one_of", "artifacts": ["../outside.py"]}]}
            )
        )

        with pytest.raises(UnwrapError) as caught:
            predicate.match(ArtifactId("@/a.py"), ProjectRootPath(tmp_path))

        assert caught.value.details["error"] == [InvalidProjectPath(path=str(tmp_path / "../outside.py"))]

    def test_match__combines_captures_when_all_items_match(self, tmp_path: Path) -> None:
        predicate = compile_predicate(
            AllPredicateConfig.model_validate(
                {
                    "type": "all",
                    "items": [
                        {"type": "glob", "pattern": "@/src/{*module}.py"},
                        {"type": "regex", "pattern": r"^@/src/(?P<module>[a-z]+)\.py$"},
                    ],
                }
            )
        )

        assert predicate.match(ArtifactId("@/src/a.py"), ProjectRootPath(tmp_path)) == {"module": "a"}
