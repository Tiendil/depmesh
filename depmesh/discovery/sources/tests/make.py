from __future__ import annotations

from pathlib import Path

from llm_tool_cli.paths import ProjectRootPath

from depmesh.discovery.artifacts import EvaluationContext
from depmesh.domain.entities import RelationId


def make_context(root: Path) -> EvaluationContext:
    return EvaluationContext(root=ProjectRootPath(root), relation_id=RelationId("tests"), captures={})
