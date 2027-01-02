from typing import NamedTuple, NewType

from llm_tool_cli.core.entities import BaseEntity

from depmesh.discovery.entities import RelationPair
from depmesh.policies.entities import (
    ActionRequestDigest,
    PolicyName,
    ProcessingOptions,
    TaskId,
    TaskStatus,
)

type CurrentTaskPairs = dict[PolicyName, dict[TaskId, RelationPair]]
TaskOrderTime = NewType("TaskOrderTime", int)


class Catalog(NamedTuple):
    """Both directions of the invocation's word and ID mapping."""

    ids: dict[str, int]
    words: dict[int, str]


class StoredActionRequest(BaseEntity):
    """The offered decision and processing inputs for a current task."""

    task_id: TaskId
    digest: ActionRequestDigest
    options: ProcessingOptions


class StoredTask(BaseEntity):
    """The database ID and status belonging to a stored task identity."""

    id: TaskId
    status: TaskStatus
