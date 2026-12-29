from __future__ import annotations

from collections.abc import Iterable, Iterator

from llm_tool_cli.core.result import Err, Ok, Result
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.entities import BindingMap, BindingName, BindingValue


class Bindings:
    """An immutable partial assignment of literal binding values."""

    __slots__ = ("_values",)

    def __init__(self, values: BindingMap) -> None:
        self._values = dict(values)

    @property
    def values(self) -> BindingMap:
        return self._values

    def get(self, name: BindingName) -> BindingValue | None:
        """Return a binding's value, or None if the name is unbound."""
        return self._values.get(name)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Bindings) and self.values == other.values

    def __hash__(self) -> int:
        return hash(frozenset(self.values.items()))

    def __repr__(self) -> str:
        return f"Bindings({dict(self.values)!r})"

    def project(self, names: frozenset[BindingName]) -> Bindings:
        """Keep only the bindings with the selected names."""
        return Bindings({name: value for name, value in self.values.items() if name in names})

    def is_compatible(self, other: Bindings) -> bool:
        """Return whether both assignments agree on every shared binding name."""
        return all(self.values.get(name, value) == value for name, value in other.values.items())

    def merge(self, *others: Bindings) -> Bindings | None:
        """Combine compatible assignments, or return None on conflict."""
        merged = dict(self.values)
        for other in others:
            for name, value in other.values.items():
                if name in merged and merged[name] != value:
                    return None
                merged[name] = value
        return Bindings(merged)


class SelectionPartition:
    """Files with the same relevant binding assignment in one selection."""

    __slots__ = ("_bindings", "_files")

    def __init__(self, bindings: Bindings, files: frozenset[ProjectPathId]) -> None:
        if not files:
            raise errors.EmptySelectionPartition(details={"bindings": dict(sorted(bindings.values.items()))})
        self._bindings = bindings
        self._files = files

    @property
    def bindings(self) -> Bindings:
        return self._bindings

    @property
    def files(self) -> frozenset[ProjectPathId]:
        return self._files

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SelectionPartition) and self.bindings == other.bindings and self.files == other.files

    def __repr__(self) -> str:
        return f"SelectionPartition(bindings={self.bindings!r}, files={self.files!r})"


type _PartitionOverlaps = tuple[SelectionPartition, list[SelectionPartition]]


class SelectionMatches:
    """A selection's unambiguous matches, partitioned by binding assignment."""

    __slots__ = ("_partitions", "_paths")

    def __init__(self, partitions: tuple[SelectionPartition, ...]) -> None:
        self._partitions = partitions
        if len(partitions) == 1:
            self._paths = partitions[0].files
            return
        assignments: set[Bindings] = set()
        filenames: set[ProjectPathId] = set()
        for partition in partitions:
            bindings = partition.bindings
            if bindings in assignments:
                raise errors.UncoalescedSelectionPartitions(
                    details={"bindings": dict(sorted(bindings.values.items()))}
                )
            partition_filenames = partition.files
            overlap = filenames.intersection(partition_filenames)
            if overlap:
                raise errors.OverlappingSelectionPartitions(details={"filename": min(overlap)})
            assignments.add(bindings)
            filenames.update(partition_filenames)
        self._paths = frozenset(filenames)

    @property
    def partitions(self) -> tuple[SelectionPartition, ...]:
        return self._partitions

    @property
    def paths(self) -> frozenset[ProjectPathId]:
        """Share one immutable set across consumers that do not need bindings."""
        return self._paths

    @classmethod
    def from_paths(cls, paths: frozenset[ProjectPathId]) -> SelectionMatches:
        """Group explicit paths without bindings."""
        if not paths:
            return cls(())
        return cls((SelectionPartition(bindings=Bindings({}), files=paths),))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SelectionMatches) and self.partitions == other.partitions

    def __repr__(self) -> str:
        return f"SelectionMatches(partitions={self.partitions!r})"

    @classmethod
    def from_partitions(cls, partitions: Iterable[SelectionPartition]) -> SelectionMatches:
        """Construct matches by coalescing nonconflicting partitions."""
        grouped: dict[Bindings, set[ProjectPathId]] = {}
        for partition in partitions:
            grouped.setdefault(partition.bindings, set()).update(partition.files)

        combined = (
            SelectionPartition(bindings=bindings, files=frozenset(files)) for bindings, files in grouped.items()
        )
        return cls(tuple(sorted(combined, key=lambda partition: min(partition.files))))

    @classmethod
    def union(cls, matches: Iterable[SelectionMatches]) -> Result[SelectionMatches]:
        """Combine matches, reporting the smallest conflicting path in the first partition with a conflict."""
        partitions = tuple(partition for match in matches for partition in match.partitions)
        assignments: dict[ProjectPathId, Bindings] = {}
        for partition in partitions:
            bindings = partition.bindings
            conflict: ProjectPathId | None = None
            for identity in partition.files:
                previous = assignments.setdefault(identity, bindings)
                if previous != bindings and (conflict is None or identity < conflict):
                    conflict = identity
            if conflict is not None:
                first = assignments[conflict]
                return Err([errors.AmbiguousSelection.from_conflict(conflict, first.values, bindings.values)])
        return Ok(cls.from_partitions(partitions))

    def project(self, names: frozenset[BindingName]) -> SelectionMatches:
        """Project binding assignments and coalesce groups that become equal."""
        if not names:
            return self.from_paths(self.paths)
        return self.from_partitions(
            SelectionPartition(bindings=partition.bindings.project(names), files=partition.files)
            for partition in self.partitions
        )

    def restrict_to(self, paths: frozenset[ProjectPathId]) -> SelectionMatches:
        """Retain the bindings of eligible paths and discard empty groups."""
        return self.from_partitions(
            SelectionPartition(bindings=part.bindings, files=files)
            for part in self.partitions
            if (files := part.files & paths)
        )

    def _overlaps(self, other: SelectionMatches) -> Iterator[_PartitionOverlaps]:
        """Pair each partition with the partitions sharing at least one filename."""
        # Each filename belongs to one partition, even when it is missing.
        by_filename = {
            filename: index for index, partition in enumerate(other.partitions) for filename in partition.files
        }
        for partition in self.partitions:
            indices = {by_filename[filename] for filename in partition.files if filename in by_filename}
            yield partition, [other.partitions[index] for index in indices]

    def intersect(self, other: SelectionMatches) -> SelectionMatches:
        """Keep overlapping filenames whose binding assignments are compatible."""
        if not self.partitions or not other.partitions:
            return SelectionMatches(())
        partitions: list[SelectionPartition] = []
        for left, overlaps in self._overlaps(other):
            for right in overlaps:
                bindings = left.bindings.merge(right.bindings)
                if bindings is None:
                    continue
                files = left.files & right.files
                partitions.append(SelectionPartition(bindings=bindings, files=files))
        return self.from_partitions(partitions)

    def subtract(self, other: SelectionMatches) -> SelectionMatches:
        """Remove overlapping filenames with compatible exclusion bindings."""
        if not self.partitions or not other.partitions:
            return self
        partitions: list[SelectionPartition] = []
        for partition, overlaps in self._overlaps(other):
            exclusions = (
                exclusion.files for exclusion in overlaps if partition.bindings.is_compatible(exclusion.bindings)
            )
            files = partition.files.difference(*exclusions)
            if files:
                partitions.append(SelectionPartition(bindings=partition.bindings, files=files))
        return self.from_partitions(partitions)


def agree_matches(identity: ProjectPathId, matches: Iterable[Bindings | None]) -> Result[Bindings | None]:
    """Require successful alternatives for one file to agree on their bindings."""
    first: Bindings | None = None
    for candidate in matches:
        if candidate is None:
            continue
        if first is None:
            first = candidate
        elif first != candidate:
            return Err([errors.AmbiguousSelection.from_conflict(identity, first.values, candidate.values)])
    return Ok(first)
