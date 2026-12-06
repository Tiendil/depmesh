from __future__ import annotations

from pathlib import Path

import pytest
from llm_tool_cli.paths import ProjectRootPath
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.discovery.artifacts import CaptureName, EvaluationContext
from depmesh.discovery.sources.list import ListSource, ListSourceConfig
from depmesh.domain.entities import ArtifactId, RelationId


class TestListSource:
    def test_variables__extracts_template_variables(self) -> None:
        source = ListSourceConfig.model_validate({"type": "list", "artifacts": ["@/tests/test_{module}.py"]})

        assert source.variables() == {CaptureName("module")}

    @pytest.mark.parametrize(
        "artifact",
        ["tests/test_{module}.py", "@/tests/{package?}/test_{module}.py"],
    )
    def test_evaluate__normalizes_and_substitutes_artifacts(self, tmp_path: Path, artifact: str) -> None:
        source = ListSource(ListSourceConfig.model_validate({"type": "list", "artifacts": [artifact]}))
        context = EvaluationContext(
            root=ProjectRootPath(tmp_path), relation_id=RelationId("tests"), captures={"module": "a", "package": ""}
        )

        assert source.evaluate(context).unwrap() == [ArtifactId("@/tests/test_a.py")]

    @pytest.mark.parametrize(("template", "expanded"), [("{package?}", ""), ("@/tests/{package?}", "@/tests/")])
    def test_evaluate__validates_paths_after_optional_substitution(
        self, tmp_path: Path, template: str, expanded: str
    ) -> None:
        source = ListSource(ListSourceConfig.model_validate({"type": "list", "artifacts": [template]}))
        context = EvaluationContext(
            root=ProjectRootPath(tmp_path), relation_id=RelationId("tests"), captures={"package": ""}
        )

        assert source.evaluate(context).unwrap_err() == [InvalidProjectPath(path=expanded)]
