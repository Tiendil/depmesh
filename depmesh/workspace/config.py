from __future__ import annotations

from llm_tool_cli.core.context import ContextValue
from llm_tool_cli.core.result import Result, unwrap_to_error

from depmesh.checks import validate_checks
from depmesh.discovery import validate_relations
from depmesh.filesets import validate_catalog, validate_fixed_groups, validate_physical_selectors
from depmesh.workspace.entities import Config, Workspace

workspace = ContextValue[Workspace]("workspace")


@unwrap_to_error
def validate_declarations(config: Config) -> Result[None]:
    """Check declarations in dependency order after parsing the configuration."""
    validate_catalog(config.catalog).unwrap()
    validate_relations(config.catalog, config.declared_relations).unwrap()
    relation_ids = {name for relation in config.declared_relations for name in (relation.id, relation.reverse_id)}
    validate_checks(config.checks, relation_ids, config.file_selectors).unwrap()
    validate_physical_selectors(config.catalog).unwrap()
    return validate_fixed_groups(config.selection_roots())


def construct_workspace(config: Config) -> Workspace:
    """Compile the configuration accepted by project validation."""
    return Workspace(
        catalog=config.catalog,
        relations=config.declared_relations,
        file_selectors=config.file_selectors,
        checks=config.checks,
        obsolete_pending_retention=config.obsolete_pending_retention,
    )
