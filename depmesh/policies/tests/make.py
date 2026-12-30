from llm_tool_cli.paths import ProjectConfigPath

from depmesh.domain.entities import RelationId
from depmesh.policies.entities import (
    PENDING,
    JobCount,
    PolicyDefinition,
    ProcessingLimits,
    ProcessingOptions,
    StatusDescription,
    TaskSelection,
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


def make_processing_options(config_path: ProjectConfigPath) -> ProcessingOptions:
    """Use the configured selection and one job without a scan or work bounds."""
    return ProcessingOptions(
        config_path=config_path,
        selection=TaskSelection(files=None, match=None),
        policy_names=(),
        relation_filters=(),
        scan=False,
        limits=ProcessingLimits(
            at_most=None, max_dispatches=None, frontier=False, jobs=JobCount(1), launch_window=None
        ),
    )
