from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING

import pydantic
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches, SelectionPartition, agree_matches
from depmesh.filesets.entities import (
    IDENTITY_SELECTOR,
    MISSING,
    BindingAvailability,
    BindingGuarantee,
    BindingName,
    BindingSource,
    BindingValue,
    FilesetName,
    FilesetPartition,
    FileStates,
    MissingValue,
    PropertyConstraint,
    PropertyName,
    PropertyValue,
    ResolvedProperties,
    StructuralSelectorKey,
)
from depmesh.filesets.selections.base import Selection, SelectionValidationContext

if TYPE_CHECKING:
    from depmesh.filesets.discovery import FilesetDiscovery
    from depmesh.filesets.matching import FilesetMatcher


class PropertySelection(Selection):
    fileset: FilesetName | None = None
    properties: Mapping[PropertyName, PropertyConstraint] = pydantic.Field(min_length=1)

    @pydantic.model_validator(mode="after")
    def validate_identity_constraint(self) -> PropertySelection:
        identity = self.properties.get(IDENTITY_SELECTOR)
        if identity is not None and identity.binding_name is None:
            raise ValueError("`identity` must use a variable constraint")
        return self

    def _candidate_filesets(self) -> Iterator[FilesetName]:
        from depmesh.workspace import workspace

        if self.fileset is not None:
            yield self.fileset
            return

        for fileset, definition in workspace.get().catalog.definitions.items():
            if all(
                constraint.may_match_template(definition.properties.get(name))
                for name, constraint in self.properties.items()
                if name != IDENTITY_SELECTOR
            ):
                yield fileset

    def _references(self) -> Iterator[FilesetName]:
        if self.fileset is not None:
            with error_scope("property selection", environment=True):
                yield self.fileset

    @unwrap_to_error
    def discover_matches(
        self, discovery: FilesetDiscovery, relevant: frozenset[BindingName]
    ) -> Result[SelectionMatches]:
        with error_scope("property selection", environment=True):
            matches: list[SelectionMatches] = []
            for fileset in self._candidate_filesets():
                members = discovery.discover_fileset(fileset).unwrap()
                partitions = (match for partition in members for match in self._match_partition(partition, relevant))
                matches.append(SelectionMatches.from_partitions(partitions))
            combined = SelectionMatches.union(matches).unwrap()
        if self.fileset is not None:
            return Ok(combined)
        return self._match_missing(discovery.matcher, relevant, combined, combined.missing_filenames)

    def _match_partition(
        self, partition: FilesetPartition, relevant: frozenset[BindingName]
    ) -> Iterator[SelectionPartition]:
        # Common properties need one evaluation per partition. Identity constraints need one per file.
        members = partition.files
        file_groups = (
            ((identity, FileStates.for_file(identity, members[identity])) for identity in sorted(members))
            if IDENTITY_SELECTOR in self.properties
            else ((min(members), members),)
        )
        for identity, files in file_groups:
            bindings = self._match_constraints(identity, partition.properties)
            if bindings is not None:
                yield SelectionPartition(bindings=bindings.project(relevant), files=files)

    @error_scope("property selection", environment=True)
    @unwrap_to_error
    def match(
        self,
        matcher: FilesetMatcher,
        identity: ProjectPathId,
        relevant: frozenset[BindingName],
    ) -> Result[Bindings | None]:
        matches: list[Bindings] = []
        for fileset in self._candidate_filesets():
            properties = matcher.resolve_member_properties(fileset, identity).unwrap()
            if properties is not None:
                bindings = self._match_constraints(identity, properties)
                if bindings is not None:
                    matches.append(bindings.project(relevant))
        return agree_matches(identity, matches)

    def _match_constraints(
        self,
        identity: ProjectPathId,
        properties: ResolvedProperties,
    ) -> Bindings | None:
        bindings: dict[BindingName, BindingValue] = {}
        for property_name, constraint in self.properties.items():
            value: PropertyValue | MissingValue = (
                PropertyValue(identity)
                if property_name == IDENTITY_SELECTOR
                else properties.get(property_name, MISSING)
            )
            matched = constraint.match(value)
            if matched is None:
                return None
            for name in matched:
                bound = matched[name]
                if bindings.setdefault(name, bound) != bound:
                    return None
        return Bindings(bindings)

    def binding_availability(self) -> BindingAvailability:
        return {name: BindingGuarantee.guaranteed for name, _ in self.binding_sources()}

    def binding_sources(self) -> Iterator[BindingSource]:
        for name, constraint in self.properties.items():
            if (binding_name := constraint.binding_name) is not None:
                source_property = name if self.fileset is not None and name != IDENTITY_SELECTOR else None
                yield binding_name, source_property

    def comparison_key(self) -> StructuralSelectorKey:
        constraints = (
            self._encode_key_parts(*constraint.comparison_parts(name))
            for name, constraint in sorted(self.properties.items())
        )
        return self._structural_key(self.fileset or "", *constraints)

    def is_fixed_operand(self) -> bool:
        return False

    def referenced_filesets(self) -> frozenset[FilesetName]:
        return frozenset() if self.fileset is None else frozenset({self.fileset})

    def _validate_self(self, context: SelectionValidationContext) -> Result[None]:
        if self.fileset is None and context.in_fileset:
            return Err([errors.InvalidSelection(reason="property selections in filesets must name a fileset")])
        if self.fileset is not None and self.fileset not in context.fileset_names:
            return Err([errors.UnknownFileset(fileset=self.fileset)])

        for name, constraint in self.properties.items():
            if name not in context.property_names:
                return Err([errors.UnknownProperty(property_name=name)])
            if not context.in_fileset and constraint.has_path_literal():
                return Err(
                    [
                        errors.InvalidSelection(
                            reason="literal file identities are not allowed in rule property constraints"
                        )
                    ]
                )
        return Ok(None)
