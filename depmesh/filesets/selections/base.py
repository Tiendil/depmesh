from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from typing import TYPE_CHECKING, NamedTuple

from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.core.result import Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets.bindings import Bindings, SelectionMatches, SelectionPartition
from depmesh.filesets.entities import (
    BindingAvailability,
    BindingName,
    BindingSource,
    FilesetName,
    FileStates,
    OperandStep,
    PhysicalSelectorOccurrence,
    PropertyName,
    SelectionLocation,
    StructuralSelectorKey,
)

if TYPE_CHECKING:
    from depmesh.filesets.discovery import FilesetDiscovery


class SelectionValidationContext(NamedTuple):
    """Known names and selection context for validation."""

    fileset_names: frozenset[FilesetName]
    property_names: frozenset[PropertyName]
    in_fileset: bool


class Selection(BaseEntity, ABC):
    """Common interface for discovery, evaluation, and validation."""

    @abstractmethod
    def discover_matches(
        self,
        discovery: FilesetDiscovery,
        relevant: frozenset[BindingName],
    ) -> Result[SelectionMatches]:
        """Discover matches partitioned by their relevant binding assignments.

        Every discovered filename belongs to exactly one returned partition.
        """
        ...

    @unwrap_to_error
    def _match_missing(
        self,
        relevant: frozenset[BindingName],
        matches: SelectionMatches,
        candidates: frozenset[ProjectPathId],
    ) -> Result[SelectionMatches]:
        """Match each missing candidate against the full selection."""
        if not candidates:
            return Ok(matches)

        partitions = []
        for partition in matches.partitions:
            files = partition.files.without((candidates,))
            if files:
                partitions.append(SelectionPartition(bindings=partition.bindings, files=files))

        for identity in sorted(candidates):
            bindings = self.match(identity, relevant).unwrap()
            if bindings is not None:
                partitions.append(
                    SelectionPartition(bindings=bindings, files=FileStates(missing_filenames=(identity,)))
                )

        return Ok(SelectionMatches.from_partitions(partitions))

    @abstractmethod
    def match(
        self,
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

    def binding_sources(self) -> Iterator[BindingSource]:
        """Yield the sources of output bindings with their scoped property names.

        Captures, the built-in identity, and catalog-wide selectors use None for the property name.
        """
        for child in self.children():
            yield from child.binding_sources()

    def children(self) -> tuple[Selection, ...]:
        """Return immediate child selections."""
        return ()

    @abstractmethod
    def comparison_key(self) -> StructuralSelectorKey:
        """Return the normalized structural key of this selection."""
        ...

    def _structural_key(self, *parts: str) -> StructuralSelectorKey:
        return StructuralSelectorKey(self._encode_key_parts(type(self).__name__, *parts))

    @staticmethod
    def _encode_key_parts(*parts: str) -> str:
        """Frame each component by its length so any string can be a key part."""
        return "".join(f"{len(part)}:{part}" for part in parts)

    def physical_selectors(self, location: SelectionLocation) -> Iterator[PhysicalSelectorOccurrence]:
        """Yield physical selectors written in this selection at the given location."""
        return iter(())

    def _physical_selectors_in_children(
        self, location: SelectionLocation, field: str
    ) -> Iterator[PhysicalSelectorOccurrence]:
        for index, child in enumerate(self.children()):
            yield from child.physical_selectors(location.add(OperandStep(field, index)))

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
