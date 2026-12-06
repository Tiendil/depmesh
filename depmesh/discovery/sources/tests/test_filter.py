from __future__ import annotations

from pathlib import Path

from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.discovery.sources import FilterSourceConfig, compile_source
from depmesh.discovery.sources.tests.make import make_context
from depmesh.domain.entities import ArtifactId


class TestFilterSource:
    def test_evaluate__propagates_child_failure(self, tmp_path: Path) -> None:
        source = compile_source(
            FilterSourceConfig.model_validate(
                {
                    "type": "filter",
                    "source": {"type": "list", "artifacts": ["../outside.py"]},
                    "predicate": {"type": "glob", "pattern": "@/**"},
                }
            )
        )

        assert source.evaluate(make_context(tmp_path)).unwrap_err() == [
            InvalidProjectPath(path=str(tmp_path / "../outside.py"))
        ]

    def test_evaluate__propagates_predicate_path_failure(self, tmp_path: Path) -> None:
        source = compile_source(
            FilterSourceConfig.model_validate(
                {
                    "type": "filter",
                    "source": {"type": "list", "artifacts": ["@/a.py"]},
                    "predicate": {"type": "one_of", "artifacts": ["../outside.py"]},
                }
            )
        )

        assert source.evaluate(make_context(tmp_path)).unwrap_err() == [
            InvalidProjectPath(path=str(tmp_path / "../outside.py"))
        ]

    def test_evaluate__keeps_matching_artifacts(self, tmp_path: Path) -> None:
        source = compile_source(
            FilterSourceConfig.model_validate(
                {
                    "type": "filter",
                    "source": {"type": "list", "artifacts": ["@/src/a.py", "@/docs/a.md"]},
                    "predicate": {"type": "glob", "pattern": "@/src/{*module}.py"},
                }
            )
        )

        assert source.evaluate(make_context(tmp_path)).unwrap() == [ArtifactId("@/src/a.py")]
