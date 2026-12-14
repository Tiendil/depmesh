from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Annotated

import pydantic
from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectGlobPattern, ProjectPathId, enumerate_files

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


class GlobSelection(Selection):
    pattern: Annotated[str, pydantic.StringConstraints(strict=True, min_length=1)]

    @pydantic.field_validator("pattern")
    @classmethod
    def validate_pattern(cls, value: str) -> str:
        pattern = ProjectGlobPattern.parse(value)
        if pattern.is_err():
            raise ValueError(pattern.unwrap_err()[0].format_message())
        return pattern.unwrap().text

    @unwrap_to_error
    def discover_matches(
        self, discovery: FilesetDiscovery, relevant: frozenset[BindingName]
    ) -> Result[SelectionMatches]:
        filenames = enumerate_files(project_config.get().project_dir, self.pattern).unwrap()
        if not filenames:
            return Ok(SelectionMatches())
        pattern = ProjectGlobPattern.parse(self.pattern).unwrap()
        if not relevant.intersection(pattern.capture_names):
            partition = SelectionPartition(bindings=Bindings(), files=FileStates(present_filenames=filenames))
            return Ok(SelectionMatches(partitions=(partition,)))

        partitions: list[SelectionPartition] = []
        for identity in sorted(filenames):
            bindings = self._match_pattern(pattern, identity, relevant)
            if bindings is not None:
                partitions.append(
                    SelectionPartition(bindings=bindings, files=FileStates(present_filenames=(identity,)))
                )
        return Ok(SelectionMatches.from_partitions(partitions))

    @unwrap_to_error
    def match(
        self,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        pattern = ProjectGlobPattern.parse(self.pattern).unwrap()
        return Ok(self._match_pattern(pattern, identity, relevant))

    @staticmethod
    def _match_pattern(
        pattern: ProjectGlobPattern,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Bindings | None:
        captures = pattern.match(identity)
        if captures is None:
            return None
        bindings = Bindings({BindingName(name): BindingText(value) for name, value in captures.items()})
        return bindings.project(relevant)

    def binding_availability(self) -> BindingAvailability:
        pattern = ProjectGlobPattern.parse(self.pattern).unwrap()
        return {BindingName(name): BindingGuarantee.guaranteed for name in pattern.capture_names}

    def binding_sources(self) -> Iterator[BindingSource]:
        return ((name, None) for name in self.binding_availability())

    def comparison_key(self) -> StructuralSelectorKey:
        matcher = ProjectGlobPattern.parse(self.pattern).unwrap().matcher()
        return self._structural_key(str(matcher.flags), matcher.pattern)

    def is_fixed_operand(self) -> bool:
        return True

    def physical_selectors(self, location: SelectionLocation) -> Iterator[PhysicalSelectorOccurrence]:
        matcher = ProjectGlobPattern.parse(self.pattern).unwrap().matcher(include_captures=False)
        yield PhysicalSelectorOccurrence(
            key=PhysicalSelectorKey(f"glob:{matcher.flags}:{matcher.pattern}"),
            location=location.add(SelectorStep(label="glob", text=self.pattern)),
        )

    def _validate_self(self, context: SelectionValidationContext) -> Result[None]:
        if context.in_fileset:
            return Ok(None)
        return Err([errors.InvalidSelection(reason="physical selections are not allowed in rules")])
