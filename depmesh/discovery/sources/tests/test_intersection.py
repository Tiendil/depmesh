from __future__ import annotations

from pathlib import Path

from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.discovery.sources import IntersectionSourceConfig, compile_source
from depmesh.discovery.sources.tests.make import make_context
from depmesh.domain.entities import ArtifactId


class TestIntersectionSource:
    def test_evaluate__propagates_child_failure(self, tmp_path: Path) -> None:
        source = compile_source(
            IntersectionSourceConfig.model_validate(
                {
                    "type": "intersection",
                    "items": [
                        {"type": "list", "artifacts": ["@/a.py"]},
                        {"type": "list", "artifacts": ["../outside.py"]},
                    ],
                }
            )
        )

        assert source.evaluate(make_context(tmp_path)).unwrap_err() == [
            InvalidProjectPath(path=str(tmp_path / "../outside.py"))
        ]

    def test_evaluate__keeps_common_artifacts(self, tmp_path: Path) -> None:
        source = compile_source(
            IntersectionSourceConfig.model_validate(
                {
                    "type": "intersection",
                    "items": [
                        {"type": "list", "artifacts": ["@/a.py", "@/b.py"]},
                        {"type": "list", "artifacts": ["@/b.py", "@/c.py"]},
                    ],
                }
            )
        )

        assert source.evaluate(make_context(tmp_path)).unwrap() == [ArtifactId("@/b.py")]
