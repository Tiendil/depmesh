from llm_tool_cli.paths import ProjectConfigPath

from depmesh.checks.entities import CheckDefinition, JobCount, ProcessingLimits, ProcessingOptions, RecordSelection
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


def make_processing_options(config_path: ProjectConfigPath) -> ProcessingOptions:
    """Use the configured selection and one job without a scan or work bounds."""
    return ProcessingOptions(
        config_path=config_path,
        selection=RecordSelection(files=None, policy=None),
        check_names=(),
        relation_filters=(),
        scan=False,
        limits=ProcessingLimits(
            at_most=None, max_dispatches=None, frontier=False, jobs=JobCount(1), launch_window=None
        ),
    )
