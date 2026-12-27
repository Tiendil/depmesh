from collections.abc import Mapping

from depmesh.checks.entities import CheckDefinition, CheckDescription, CheckMode, CheckName, ModeName
from depmesh.domain.entities import RelationId

STATUS_FIELDS = {
    "statuses": {"passed": "Passed.", "failed": "Failed.", "pending": "No result yet."},
    "final_statuses": ["passed", "failed"],
}


def make_check(
    *,
    relation: RelationId,
    description: CheckDescription | None = None,
    prerequisites: tuple[CheckName, ...] = (),
    modes: Mapping[ModeName, CheckMode] | None = None,
) -> CheckDefinition:
    """Make a manual check for tests of relation, prerequisite and mode selection."""
    return CheckDefinition.model_validate(
        {
            "relation": relation,
            "description": description,
            "prerequisites": prerequisites,
            "modes": modes if modes is not None else {},
            **STATUS_FIELDS,
        }
    )
