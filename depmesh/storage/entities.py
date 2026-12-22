from llm_tool_cli.core.entities import BaseEntity

from depmesh.checks.entities import CheckStatus, RecordId


class StoredRecord(BaseEntity):
    """The database ID and status belonging to a stored record identity."""

    id: RecordId
    status: CheckStatus
