from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, Annotated, Self

import pydantic
from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.result import Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectGlobPattern, ProjectPathId, enumerate_project_files

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches, SelectionPartition
from depmesh.filesets.entities import (
    BindingAvailability,
    BindingGuarantee,
    BindingName,
    BindingSource,
    BindingText,
    FileStates,
    PhysicalSelectorKey,
    PhysicalSelectorOccurrence,
    SelectionLocation,
    SelectorStep,
    StructuralSelectorKey,
)
from depmesh.filesets.selections.base import Selection, SelectionValidationContext

if TYPE_CHECKING:
    from depmesh.filesets.discovery import FilesetDiscovery
    from depmesh.filesets.matching import FilesetMatcher


class GlobSelection(Selection):
    pattern: Annotated[str, pydantic.StringConstraints(strict=True, min_length=1)]
    _parsed_pattern: ProjectGlobPattern = pydantic.PrivateAttr()

    def model_post_init(self, context: object) -> None:
        pattern = ProjectGlobPattern.parse(self.pattern)
        if pattern.is_err():
            error = ValueError(pattern.unwrap_err()[0].format_message())
            raise pydantic.ValidationError.from_exception_data(
                type(self).__name__,
                [{"type": "value_error", "loc": ("pattern",), "input": self.pattern, "ctx": {"error": error}}],
            )
        self._parsed_pattern = pattern.unwrap()
        object.__setattr__(self, "pattern", self._parsed_pattern.text)

    def __deepcopy__(self, memo: dict[int, object] | None = None) -> Self:
        # Both values are immutable, and ProjectGlobPattern cannot be deep-copied.
        return self.__copy__()

    def model_copy(self, *, update: Mapping[str, object] | None = None, deep: bool = False) -> Self:
        # Pydantic's copy updates skip initialization and would keep the previous matcher.
        if update and "pattern" in update:
            return self.model_validate(update)
        return super().model_copy(update=update, deep=deep)

    @unwrap_to_error
    def discover_matches(
        self, discovery: FilesetDiscovery, relevant: frozenset[BindingName]
    ) -> Result[SelectionMatches]:
        filenames = enumerate_project_files(project_config.get().project_dir, self._parsed_pattern).unwrap()
        if not filenames:
            return Ok(SelectionMatches())
        if not relevant.intersection(self._parsed_pattern.capture_names):
            partition = SelectionPartition(bindings=Bindings(), files=FileStates(present_filenames=filenames))
            return Ok(SelectionMatches(partitions=(partition,)))

        partitions: list[SelectionPartition] = []
        for identity in sorted(filenames):
            bindings = self._match_pattern(identity, relevant)
            if bindings is None:
                raise errors.GlobEnumerationMismatch(details={"pattern": self.pattern, "identity": identity})
            partitions.append(SelectionPartition(bindings=bindings, files=FileStates(present_filenames=(identity,))))
        return Ok(SelectionMatches.from_partitions(partitions))

    def match(
        self,
        matcher: FilesetMatcher,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        return Ok(self._match_pattern(identity, relevant))

    def _match_pattern(
        self,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Bindings | None:
        captures = self._parsed_pattern.match(identity)
        if captures is None:
            return None
        bindings = Bindings({BindingName(name): BindingText(value) for name, value in captures.items()})
        return bindings.project(relevant)

    def binding_availability(self) -> BindingAvailability:
        return {BindingName(name): BindingGuarantee.guaranteed for name in self._parsed_pattern.capture_names}

    def binding_sources(self) -> Iterator[BindingSource]:
        return ((name, None) for name in self.binding_availability())

    def comparison_key(self) -> StructuralSelectorKey:
        matcher = self._parsed_pattern.matcher()
        return self._structural_key(str(matcher.flags), matcher.pattern)

    def is_fixed_operand(self) -> bool:
        return True

    def physical_selectors(self, location: SelectionLocation) -> Iterator[PhysicalSelectorOccurrence]:
        matcher = self._parsed_pattern.matcher(include_captures=False)
        yield PhysicalSelectorOccurrence(
            key=PhysicalSelectorKey(f"glob:{matcher.flags}:{matcher.pattern}"),
            location=location.add(SelectorStep(label="glob", text=self.pattern)),
        )

    def _validate_self(self, context: SelectionValidationContext) -> Result[None]:
        return context.validate_physical_selection()
