from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, NamedTuple

from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.core.result import Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets.bindings import Bindings, SelectionMatches
from depmesh.filesets.entities import BindingAvailability, BindingName, FilesetName, PropertyName

if TYPE_CHECKING:
    from depmesh.filesets.context import SelectionContext


class SelectionValidationContext(NamedTuple):
    """Names, expression scope, and diagnostic location for contextual validation."""

    fileset_names: frozenset[FilesetName]
    property_names: frozenset[PropertyName]
    in_fileset: bool
    location: str


class Selection(BaseEntity, ABC):
    """Common interface for discovery, evaluation, and validation."""

    @abstractmethod
    def discover_matches(
        self,
        context: SelectionContext,
        relevant: frozenset[BindingName],
    ) -> Result[SelectionMatches]:
        """Discover existing matches, partitioned by their relevant binding assignments.

        Every discovered filename belongs to exactly one returned partition.
        """
        ...

    @abstractmethod
    def match(
        self,
        context: SelectionContext,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        """Evaluate a validated selection against an eligible project path.

        Return relevant bindings on success, or None for no match.
        """
        ...

    @abstractmethod
    def binding_availability(self) -> BindingAvailability:
        """Determine the binding names this selection can and must supply."""
        ...

    def children(self) -> tuple[Selection, ...]:
        """Return immediate child selections."""
        return ()

    def referenced_filesets(self) -> frozenset[FilesetName]:
        """Return the names of all filesets referenced by this selection."""
        return frozenset(name for child in self.children() for name in child.referenced_filesets())

    @unwrap_to_error
    def validate_in_context(self, context: SelectionValidationContext) -> Result[None]:
        """Validate this selection before its children, stopping at the first failure."""
        self._validate_self(context).unwrap()
        for child in self.children():
            child.validate_in_context(context).unwrap()
        return Ok(None)

    def _validate_self(self, context: SelectionValidationContext) -> Result[None]:
        """Validate this selection without validating its children."""
        return Ok(None)
