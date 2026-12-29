from depmesh.checks.entities import CheckDefinition
from depmesh.domain.entities import RelationId

STATUS_FIELDS = {
    "statuses": {"passed": "Passed.", "failed": "Failed.", "pending": "No result yet."},
    "processors": {
        "review": {
            "kind": "action_request",
            "input": ["pending"],
            "output": ["passed", "failed"],
            "text": "Check {source} against {target}.",
        }
    },
}


def make_check(*, relation: RelationId) -> CheckDefinition:
    """Make a manual check for tests of check selection and validation."""
    return CheckDefinition.model_validate({"relation": relation, **STATUS_FIELDS})
