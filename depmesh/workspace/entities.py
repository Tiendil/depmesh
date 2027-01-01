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
from llm_tool_cli.output.journal import JournalConfig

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
from depmesh.filesets.errors import InvalidFilesetExpression, UnknownFileset, UnknownFilesetArgument
from depmesh.policies.entities import (
    DEFAULT_PROCESSOR_PROMPT_TEMPLATE,
    FilesetExpression,
    JobCount,
    PolicyDefinitions,
    PolicyName,
    PositiveDuration,
    ProcessorPromptTemplate,
    StatusDefinitions,
    TaskContext,
    parse_processor_prompt_template,
)
from depmesh.policies.errors import UnknownPolicy

_selection_input: pydantic.TypeAdapter[SelectionExpression] = pydantic.TypeAdapter(SelectionInput)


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
    jobs: JobCount = JobCount(1)
    journal: JournalConfig = pydantic.Field(default_factory=JournalConfig)
    obsolete_pending_retention: PositiveDuration = timedelta(days=1)
    processor_prompt_template: Annotated[
        ProcessorPromptTemplate, pydantic.ValidateAs(pydantic.StrictStr, parse_processor_prompt_template)
    ] = DEFAULT_PROCESSOR_PROMPT_TEMPLATE
    filesets: Annotated[
        Mapping[FilesetName, FilesetDefinition],
        pydantic.ValidateAs(Mapping[FilesetName, FilesetInput], _compile_filesets),
    ] = pydantic.Field(default_factory=dict)
    relations: Mapping[RelationId, RelationInput] = pydantic.Field(default_factory=dict)
    statuses: StatusDefinitions = pydantic.Field(default_factory=dict)
    policies: PolicyDefinitions = pydantic.Field(default_factory=dict)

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
    jobs: JobCount
    obsolete_pending_retention: timedelta
    processor_prompt_template: ProcessorPromptTemplate
    statuses: StatusDefinitions
    policies: PolicyDefinitions

    def parse_fileset_expression(self, text: FilesetExpression) -> Result[SelectionExpression]:
        """Check syntax and catalog references without running any fileset sources."""
        try:
            expression = _selection_input.validate_python(text)
        except pydantic.ValidationError as error:
            reason = error.errors()[0]["msg"].removeprefix("Value error, ")
            return Err([InvalidFilesetExpression(reason=reason).with_cause(error)])

        validation = expression.validate_in_context(self.catalog.validation_context(in_fileset=True))
        if validation.is_err():
            problem = validation.unwrap_err()[0]
            # An unknown reference has its own argument diagnostic with the fileset name.
            if isinstance(problem, UnknownFileset):
                return Err([UnknownFilesetArgument(fileset=problem.fileset)])
            return Err([InvalidFilesetExpression(reason=problem.format_message())])
        return Ok(expression)

    @cached_property
    def _relations_by_id(self) -> dict[RelationId, Relation]:
        return {
            relation_id: relation for relation in self.relations for relation_id in (relation.id, relation.reverse_id)
        }

    def get_relation(self, relation_id: RelationId) -> Relation:
        """Return the canonical relation for either of its configured IDs."""
        return self._relations_by_id[relation_id]

    def task_contexts(self, names: Iterable[PolicyName]) -> dict[PolicyName, TaskContext]:
        """Resolve the current descriptions and canonical direction once per distinct policy."""
        contexts = {}
        for name in dict.fromkeys(names):
            policy = self.policies[name]
            relation = self.get_relation(policy.relation)
            contexts[name] = TaskContext(description=policy.description, relation=self.directions_by_id[relation.id])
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

    def select_policies(self, *, policy_names: Sequence[PolicyName]) -> Result[PolicyDefinitions]:
        """Return named policies in declaration order, or all policies for an unrestricted selection."""
        if not policy_names:
            return Ok(self.policies)

        names = dict.fromkeys(policy_names)
        problems: EnvironmentErrors = [UnknownPolicy(policy=name) for name in names if name not in self.policies]
        if problems:
            return Err(problems)
        return Ok({name: policy for name, policy in self.policies.items() if name in names})
