from __future__ import annotations

from depmesh.filesets import FilesetCatalog
from depmesh.workspace.entities import Config, Workspace


def construct_workspace(config: Config) -> Workspace:
    return Workspace(
        catalog=FilesetCatalog(definitions=config.filesets),
        relations=config.relations,
        rules=config.rules,
    )
