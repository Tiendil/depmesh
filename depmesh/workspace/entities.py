from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import timedelta
from enum import StrEnum
from functools import cached_property
from types import MappingProxyType
from typing import Annotated, Literal

import pydantic
from llm_tool_cli.config import BaseConfig
from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.core.errors import EnvironmentErrors
from llm_tool_cli.core.result import Err, Ok, Result

from depmesh.checks import resolve_check_modes
from depmesh.checks.entities import (
    CheckDefinitions,
    CheckMode,
    CheckName,
    CheckRecordContext,
    ModeName,
    PositiveDuration,
)
from depmesh.checks.errors import UnknownCheck, UnknownRelationFilter
from depmesh.discovery.entities import Relation, Rule, RuleExpressionText
from depmesh.domain.entities import RelationDescription, RelationDirection, RelationId
from depmesh.expressions import RuleExpressionInput, SelectionInput
from depmesh.filesets import (
    FilesetCatalog,
    FilesetDefinition,
    FilesetDescriptor,
    SelectionExpression,
    SelectionRoot,
    SourceInput,
    parse_source_input,
)
from depmesh.filesets.entities import (
    FilesetName,
    SelectionLocation,
    SelectionOwner,
    fileset_owner,
)


class RuleEndpoint(StrEnum):
    source = "source"
    target = "target"


class _ExpressionFileset(FilesetDescriptor):
    files: SelectionInput

    def selection(self) -> SelectionExpression:
        return self.files


type _Descriptor = _ExpressionFileset | SourceInput


def _parse_fileset(value: object) -> _Descriptor:
    """Accept an expression shorthand or a descriptor with optional properties."""
    if isinstance(value, str):
        value = {"files": value}
    elif isinstance(value, Mapping):
        source = parse_source_input(value)
        if source is not None:
            return source
    return _ExpressionFileset.model_validate(value)


type FilesetInput = Annotated[_Descriptor, pydantic.PlainValidator(_parse_fileset)]


def _compile_filesets(descriptors: Mapping[FilesetName, FilesetInput]) -> Mapping[FilesetName, FilesetDefinition]:
    return {
        name: FilesetDefinition(selection=source.selection(), properties=source.properties)
        for name, source in descriptors.items()
    }


class RelationInput(BaseEntity):
    reverse_id: RelationId
    description: RelationDescription | None = None
    reverse_description: RelationDescription | None = None
    rules: tuple[RuleExpressionInput, ...] = ()

    @pydantic.field_validator("rules", mode="wrap")
    @classmethod
    def validate_rules(
        cls, value: object, handler: pydantic.ValidatorFunctionWrapHandler
    ) -> tuple[RuleExpressionInput, ...]:
        """Keep each parser error at the rules field without an array index."""
        try:
            rules: tuple[RuleExpressionInput, ...] = handler(value)
        except pydantic.ValidationError as error:
            raise pydantic.ValidationError.from_exception_data(
                error.title,
                [
                    {"type": issue["type"], "input": issue["input"], "ctx": issue.get("ctx", {})}
                    for issue in error.errors()
                ],
            ) from error
        return rules

    def to_relation(self, relation_id: RelationId) -> Relation:
        return Relation(
            id=relation_id,
            reverse_id=self.reverse_id,
            description=self.description,
            reverse_description=self.reverse_description,
            rules=tuple(
                Rule(expression=RuleExpressionText(text), source=source, target=target)
                for text, source, target in self.rules
            ),
        )


class Config(BaseConfig[Literal[3]]):
    obsolete_pending_retention: PositiveDuration = timedelta(days=1)
    filesets: Annotated[
        Mapping[FilesetName, FilesetDefinition],
        pydantic.ValidateAs(Mapping[FilesetName, FilesetInput], _compile_filesets),
    ] = pydantic.Field(default_factory=dict)
    relations: Mapping[RelationId, RelationInput] = pydantic.Field(default_factory=dict)
    checks: CheckDefinitions = pydantic.Field(default_factory=dict)

    @cached_property
    def catalog(self) -> FilesetCatalog:
        return FilesetCatalog(definitions=self.filesets)

    @cached_property
    def declared_relations(self) -> tuple[Relation, ...]:
        return tuple(table.to_relation(name) for name, table in self.relations.items())

    def selection_roots(self) -> Iterator[tuple[SelectionRoot, SelectionLocation]]:
        """Locate every fileset definition and rule endpoint in declaration order."""
        for name, definition in self.filesets.items():
            yield definition.selection, SelectionLocation(fileset_owner(name), steps=())
        for relation in self.declared_relations:
            for rule in relation.rules:
                label = rule.diagnostic_label(relation.id)
                for side, selection in ((RuleEndpoint.source, rule.source), (RuleEndpoint.target, rule.target)):
                    yield selection, SelectionLocation(SelectionOwner(f"{label} > {side}"), steps=())


class Workspace(BaseEntity):
    catalog: FilesetCatalog
    relations: tuple[Relation, ...]
    obsolete_pending_retention: timedelta
    checks: CheckDefinitions

    @cached_property
    def _relations_by_id(self) -> dict[RelationId, Relation]:
        return {
            relation_id: relation for relation in self.relations for relation_id in (relation.id, relation.reverse_id)
        }

    def get_relation(self, relation_id: RelationId) -> Relation:
        """Return the canonical relation for either of its configured IDs."""
        return self._relations_by_id[relation_id]

    def check_record_contexts(self, names: Iterable[CheckName]) -> dict[CheckName, CheckRecordContext]:
        """Resolve the current descriptions and canonical direction once per distinct check."""
        contexts = {}
        for name in dict.fromkeys(names):
            check = self.checks[name]
            relation = self.get_relation(check.relation)
            contexts[name] = CheckRecordContext(
                description=check.description, relation=self.directions_by_id[relation.id]
            )
        return contexts

    @cached_property
    def _directions_by_id(self) -> dict[RelationId, RelationDirection]:
        return {
            relation_id: RelationDirection(id=relation_id, description=description)
            for relation in self.relations
            for relation_id, description in (
                (relation.id, relation.description),
                (relation.reverse_id, relation.reverse_description),
            )
        }

    @property
    def directions_by_id(self) -> Mapping[RelationId, RelationDirection]:
        # A cached mapping proxy would prevent deep copies of the workspace.
        return MappingProxyType(self._directions_by_id)

    def select_checks(
        self, *, check_names: Sequence[CheckName], relation_filters: Sequence[RelationId]
    ) -> Result[CheckDefinitions]:
        """Select checks matching both filters, in declaration order. An empty filter imposes no restriction."""
        if not check_names and not relation_filters:
            return Ok(self.checks)

        names = dict.fromkeys(check_names)
        problems: EnvironmentErrors = [UnknownCheck(check=name) for name in names if name not in self.checks]

        matched_ids: set[RelationId] = set()
        if relation_filters:
            requested = dict.fromkeys(relation_filters)
            for relation in self.relations:
                if relation.id in requested or relation.reverse_id in requested:
                    matched_ids.update((relation.id, relation.reverse_id))

            problems.extend(
                UnknownRelationFilter(relation=relation_id)
                for relation_id in requested
                if relation_id not in matched_ids
            )

        if problems:
            return Err(problems)
        return Ok(
            {
                name: check
                for name, check in self.checks.items()
                if (not names or name in names) and (not relation_filters or check.relation in matched_ids)
            }
        )

    def select_check_modes(
        self,
        mode: ModeName,
        *,
        check_names: Sequence[CheckName],
        relation_filters: Sequence[RelationId],
    ) -> Result[dict[CheckName, CheckMode]]:
        """Resolve the mode before restricting the matching checks by relation."""
        resolved = resolve_check_modes(self.checks, mode, check_names)
        selected = self.select_checks(check_names=(), relation_filters=relation_filters)
        if resolved.is_err() or selected.is_err():
            return Err((resolved.err() or []) + (selected.err() or []))

        modes = resolved.unwrap()
        return Ok({name: modes[name] for name in selected.unwrap() if name in modes})
