from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Generator, Iterator
from typing import TYPE_CHECKING, ClassVar, NamedTuple

from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches, SelectionPartition
from depmesh.filesets.entities import (
    BindingAvailability,
    BindingName,
    BindingSource,
    FilesetName,
    FileStates,
    FixedGroupOccurrence,
    OperandStep,
    PhysicalSelectorOccurrence,
    PropertyName,
    SelectionLocation,
    StructuralSelectorKey,
)

if TYPE_CHECKING:
    from depmesh.filesets.discovery import FilesetDiscovery
    from depmesh.filesets.matching import FilesetMatcher


type Evaluation[T] = Generator[FilesetName, None, T]


@unwrap_to_error
def evaluate[T](steps: Evaluation[T], resolve: Callable[[FilesetName], Evaluation[T]]) -> Result[T]:
    """Run a selection, suspending it until each requested fileset has been cached.

    Only operands within one expression delegate with yield from. Each fileset
    has its own generator so reference depth does not consume the Python stack.
    """
    stack = [steps]
    try:
        while True:
            try:
                fileset = next(stack[-1])
            except StopIteration as finished:
                stack.pop()
                if not stack:
                    return Ok(finished.value)
            else:
                stack.append(resolve(fileset))
    finally:
        # A failed child leaves its parents suspended inside their error scopes.
        for pending in reversed(stack):
            pending.close()


class SelectionValidationContext(NamedTuple):
    """Known names and selection context for validation."""

    fileset_names: frozenset[FilesetName]
    property_names: frozenset[PropertyName]
    in_fileset: bool

    def validate_physical_selection(self) -> Result[None]:
        """Allow exact paths and globs only in fileset definitions."""
        if self.in_fileset:
            return Ok(None)
        return Err([errors.InvalidSelection(reason="physical selections are not allowed in rules")])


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

    def discovery_steps(
        self, discovery: FilesetDiscovery, relevant: frozenset[BindingName]
    ) -> Evaluation[SelectionMatches]:
        """Resolve a leaf's reference before discovering its members."""
        yield from self._references()
        return self.discover_matches(discovery, relevant).unwrap()

    @unwrap_to_error
    def _match_missing(
        self,
        matcher: FilesetMatcher,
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
            bindings = self.match(matcher, identity, relevant).unwrap()
            if bindings is not None:
                partitions.append(
                    SelectionPartition(bindings=bindings, files=FileStates(missing_filenames=(identity,)))
                )

        return Ok(SelectionMatches.from_partitions(partitions))

    @abstractmethod
    def match(
        self,
        matcher: FilesetMatcher,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        """Evaluate a validated selection against an eligible project path.

        Return relevant bindings on success, or None for no match.
        """
        ...

    def match_steps(
        self, matcher: FilesetMatcher, identity: ProjectPathId, relevant: frozenset[BindingName]
    ) -> Evaluation[Bindings | None]:
        """Resolve a leaf's reference before matching one path."""
        yield from self._references()
        return self.match(matcher, identity, relevant).unwrap()

    def _references(self) -> Iterator[FilesetName]:
        """A leaf in a fileset definition references at most one named fileset."""
        return iter(self.referenced_filesets())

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

    @abstractmethod
    def is_fixed_operand(self) -> bool:
        """Return whether this selection may be an operand of a fixed group."""
        ...

    def fixed_groups(self, location: SelectionLocation) -> Iterator[FixedGroupOccurrence]:
        """Yield fixed groups written in this selection, with nested groups first."""
        return iter(())

    def physical_selectors(self, location: SelectionLocation) -> Iterator[PhysicalSelectorOccurrence]:
        """Yield physical selectors written in this selection at the given location."""
        return iter(())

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


class SetOperation(Selection):
    """A selection with operands addressed by field name and position."""

    operand_field: ClassVar[str]

    def discover_matches(
        self, discovery: FilesetDiscovery, relevant: frozenset[BindingName]
    ) -> Result[SelectionMatches]:
        return evaluate(self.discovery_steps(discovery, relevant), discovery.resolve)

    def match(
        self, matcher: FilesetMatcher, identity: ProjectPathId, relevant: frozenset[BindingName]
    ) -> Result[Bindings | None]:
        return evaluate(self.match_steps(matcher, identity, relevant), lambda name: matcher.resolve(name, identity))

    def located_children(self, location: SelectionLocation) -> Iterator[tuple[Selection, SelectionLocation]]:
        """Visit operands in declaration order, even when comparison ignores order."""
        for index, child in enumerate(self.children()):
            yield child, location.add(OperandStep(self.operand_field, index))

    def is_fixed_operand(self) -> bool:
        return all(child.is_fixed_operand() for child in self.children())

    def fixed_groups(self, location: SelectionLocation) -> Iterator[FixedGroupOccurrence]:
        for child, child_location in self.located_children(location):
            yield from child.fixed_groups(child_location)

        # An empty union can belong to a fixed group without being one itself.
        if self.children() and self.is_fixed_operand():
            yield FixedGroupOccurrence(key=self.comparison_key(), location=location)

    def physical_selectors(self, location: SelectionLocation) -> Iterator[PhysicalSelectorOccurrence]:
        for child, child_location in self.located_children(location):
            yield from child.physical_selectors(child_location)
