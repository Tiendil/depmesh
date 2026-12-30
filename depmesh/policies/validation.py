from __future__ import annotations

from collections.abc import Set

from llm_tool_cli.core.errors import EnvironmentErrors, error_scope
from llm_tool_cli.core.result import Err, Ok, Result

from depmesh.domain.entities import FilesetName, RelationId
from depmesh.policies import errors
from depmesh.policies.entities import PolicyDefinitions


def validate_policies(
    policies: PolicyDefinitions, relation_ids: set[RelationId], filesets: Set[FilesetName]
) -> Result[None]:
    """Validate references to relation directions, other policies and filesets."""
    problems: EnvironmentErrors = []
    for name, policy in policies.items():
        with error_scope(f"policy `{name}`", environment=True):
            if policy.relation not in relation_ids:
                problems.append(errors.UnknownRelation(relation=policy.relation))
            for prerequisite in policy.prerequisites:
                if prerequisite == name:
                    problems.append(errors.SelfPrerequisite())
                elif prerequisite not in policies:
                    problems.append(errors.UnknownPrerequisite(prerequisite=prerequisite))
            if policy.files is not None and policy.files not in filesets:
                problems.append(errors.UnknownPolicyFileset(fileset=policy.files))
    return Err(problems) if problems else Ok(None)
