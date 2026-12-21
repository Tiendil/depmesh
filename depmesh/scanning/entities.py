from collections.abc import Mapping
from typing import NewType

from llm_tool_cli.core.entities import BaseEntity

from depmesh.checks.entities import CheckName, RecordIdentity
from depmesh.discovery.entities import RelationPair

type PairsByCheck = dict[CheckName, frozenset[RelationPair]]
FileCount = NewType("FileCount", int)


class ScanResult(BaseEntity):
    """Record identities in check order and the number of distinct endpoint paths examined."""

    identities_by_check: Mapping[CheckName, frozenset[RecordIdentity]]
    files_examined: FileCount
