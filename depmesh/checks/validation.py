from __future__ import annotations

from llm_tool_cli.core.errors import EnvironmentErrors, error_scope
from llm_tool_cli.core.result import Err, Ok, Result

from depmesh.checks import errors
from depmesh.checks.entities import CheckDefinitions
from depmesh.domain.entities import RelationId


def validate_checks(checks: CheckDefinitions, relation_ids: set[RelationId]) -> Result[None]:
    """Validate check references against both directions of the declared relations."""
    problems: EnvironmentErrors = []
    for name, check in checks.items():
        if check.relation not in relation_ids:
            with error_scope(f"check `{name}`", environment=True):
                problems.append(errors.UnknownRelation(relation=check.relation))
    return Err(problems) if problems else Ok(None)
