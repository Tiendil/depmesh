from depmesh.checks.entities import CheckDefinition
from depmesh.domain.entities import RelationId

STATUS_FIELDS = {
    "statuses": {"passed": "Passed.", "failed": "Failed.", "pending": "No result yet."},
    "final_statuses": ["passed", "failed"],
}


def make_check(*, relation: RelationId) -> CheckDefinition:
    """Make a manual check for tests of relation, prerequisite and mode selection."""
    return CheckDefinition.model_validate({"relation": relation, **STATUS_FIELDS})
