from llm_tool_cli.paths import ProjectConfigPath

from depmesh.domain.entities import RelationId
from depmesh.policies.entities import (
    PENDING,
    JobCount,
    PolicyDefinition,
    PolicyName,
    ProcessingLimits,
    ProcessingOptions,
    StatusDescription,
    TaskStatus,
)

STATUS_DEFINITIONS = {
    PENDING: StatusDescription("No result yet."),
    TaskStatus("passed"): StatusDescription("Passed."),
    TaskStatus("failed"): StatusDescription("Failed."),
}
STATUS_FIELDS = {
    "statuses": ["passed", "failed", "pending"],
    "processors": {
        "review": {
            "kind": "action_request",
            "input": ["pending"],
            "output": ["passed", "failed"],
            "text": "Check {source} against {target}.",
        }
    },
}


def make_policy(*, relation: RelationId) -> PolicyDefinition:
    """Build a policy with one action request processor."""
    return PolicyDefinition.model_validate({"relation": relation, **STATUS_FIELDS})


def make_processing_options(
    config_path: ProjectConfigPath, *, policy_names: tuple[PolicyName, ...]
) -> ProcessingOptions:
    """Use the named policies' configured files and one job without a scan or work bounds."""
    return ProcessingOptions(
        config_path=config_path,
        files=None,
        policy_names=policy_names,
        scan=False,
        limits=ProcessingLimits(max_dispatches=None, jobs=JobCount(1), soft_stop_after=None),
    )
