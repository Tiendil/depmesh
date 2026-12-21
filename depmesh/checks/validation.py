from __future__ import annotations

from llm_tool_cli.core.errors import EnvironmentErrors, error_scope
from llm_tool_cli.core.result import Err, Ok, Result

from depmesh.checks import errors
from depmesh.checks.entities import CheckDefinitions
from depmesh.domain.entities import RelationId


def validate_checks(checks: CheckDefinitions, relation_ids: set[RelationId]) -> Result[None]:
    """Validate references to relation directions and other checks."""
    problems: EnvironmentErrors = []
    for name, check in checks.items():
        with error_scope(f"check `{name}`", environment=True):
            if check.relation not in relation_ids:
                problems.append(errors.UnknownRelation(relation=check.relation))
            for prerequisite in check.prerequisites:
                if prerequisite == name:
                    problems.append(errors.SelfPrerequisite())
                elif prerequisite not in checks:
                    problems.append(errors.UnknownPrerequisite(prerequisite=prerequisite))
    return Err(problems) if problems else Ok(None)
