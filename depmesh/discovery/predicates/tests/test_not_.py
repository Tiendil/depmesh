from __future__ import annotations

from pathlib import Path

import pytest
from llm_tool_cli.core.result import UnwrapError
from llm_tool_cli.paths import ProjectRootPath
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.discovery.predicates import NotPredicateConfig, compile_predicate
from depmesh.domain.entities import ArtifactId


class TestNotPredicate:
    def test_match__does_not_turn_child_error_into_match(self, tmp_path: Path) -> None:
        predicate = compile_predicate(
            NotPredicateConfig.model_validate(
                {"type": "not", "item": {"type": "one_of", "artifacts": ["../outside.py"]}}
            )
        )

        with pytest.raises(UnwrapError) as caught:
            predicate.match(ArtifactId("@/a.py"), ProjectRootPath(tmp_path))

        assert caught.value.details["error"] == [InvalidProjectPath(path=str(tmp_path / "../outside.py"))]

    def test_match__success_when_item_does_not_match(self, tmp_path: Path) -> None:
        predicate = compile_predicate(
            NotPredicateConfig.model_validate(
                {"type": "not", "item": {"type": "one_of", "artifacts": ["@/src/excluded.py"]}}
            )
        )

        assert predicate.match(ArtifactId("@/src/included.py"), ProjectRootPath(tmp_path)) == {}
