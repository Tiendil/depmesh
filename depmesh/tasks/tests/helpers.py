from typing import TypedDict

from llm_tool_cli.paths import ProjectPathId

from depmesh import storage
from depmesh.domain.entities import RelationId
from depmesh.policies.entities import PolicyName, TaskCutoff, TaskField, TaskIdentity, TaskLimit, TaskSelection
from depmesh.storage.tests.helpers import StoredTask, read_tasks
from depmesh.tasks.entities import ResolvedTaskSelection
from depmesh.tasks.listing import resolve_task_selection


class _PolicySelection(TypedDict):
    selection: TaskSelection | None
    policy_names: tuple[PolicyName, ...]
    relation_filters: tuple[RelationId, ...]


class _QueryOutput(TypedDict):
    fields: tuple[TaskField, ...] | None
    order_by: tuple[TaskField, ...] | None
    limit: TaskLimit | None


ALL_POLICIES = _PolicySelection(selection=None, policy_names=(), relation_filters=())
FULL_OUTPUT = _QueryOutput(fields=None, order_by=None, limit=None)


def unrestricted_selection() -> ResolvedTaskSelection:
    """Match tasks of every configured policy without evaluating filesets."""
    return resolve_task_selection(**ALL_POLICIES).unwrap()


def resolve_policies(*policy_names: PolicyName) -> ResolvedTaskSelection:
    """Resolve the configured files and matching modes for a scan."""
    return resolve_task_selection(
        selection=TaskSelection(files=None, match=None), policy_names=policy_names, relation_filters=()
    ).unwrap()


def queue(*pairs: tuple[str, str, str]) -> list[StoredTask]:
    tasks = [
        TaskIdentity(
            policy=PolicyName(policy),
            source=ProjectPathId(source),
            target=ProjectPathId(target),
            source_digest=None,
            target_digest=None,
        )
        for policy, source, target in pairs
    ]
    storage.apply(deactivate=(), reactivate=(), enqueue=tasks, policies=(), cutoff=TaskCutoff(0)).unwrap()
    return read_tasks()
