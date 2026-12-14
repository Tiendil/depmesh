from __future__ import annotations

from llm_tool_cli.core.context import ContextValue

from depmesh.filesets import FilesetCatalog
from depmesh.workspace.entities import Config, Workspace

workspace = ContextValue[Workspace]("workspace")


def construct_workspace(config: Config) -> Workspace:
    return Workspace(
        catalog=FilesetCatalog(definitions=config.filesets),
        relations=config.relations,
        rules=config.rules,
    )
