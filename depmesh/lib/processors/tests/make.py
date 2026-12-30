from llm_tool_cli.paths import ProjectPathId

from depmesh.domain.entities import FileState
from depmesh.policies.entities import PolicyName, TaskDetails, TaskId, TaskReport, TaskStatus


def review_batch() -> tuple[TaskDetails, TaskDetails]:
    first = TaskDetails(
        task_id=TaskId(7),
        policy=PolicyName("review"),
        source=ProjectPathId("@/src/é.py"),
        source_state=FileState.missing,
        target=ProjectPathId("@/README.md"),
        target_state=FileState.present,
        status=TaskStatus("review"),
        report=TaskReport("Check.\n"),
    )
    second = first.replace(task_id=TaskId(3), source=ProjectPathId("@/src/module.py"), report=None)
    return first, second
