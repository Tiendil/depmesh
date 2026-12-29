"""Named fileset definitions and their catalog."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from functools import cached_property
from typing import Self

from llm_tool_cli.core.entities import BaseEntity

from depmesh.filesets.entities import IDENTITY_SELECTOR, BindingName, FilesetName, PropertyConstraint, PropertyName
from depmesh.filesets.properties import PropertyDefinitions
from depmesh.filesets.selections import FilesetSource, SelectionExpression, SelectionValidationContext


class FilesetDefinition(BaseEntity):
    selection: SelectionExpression | FilesetSource
    properties: PropertyDefinitions

    def relevant_binding_names(self) -> frozenset[BindingName]:
        """Return the binding names needed to resolve this fileset's properties."""
        return frozenset(name for template in self.properties.values() for name, _ in template.references())


class FilesetCatalog(BaseEntity):
    definitions: Mapping[FilesetName, FilesetDefinition]

    @cached_property
    def fileset_names(self) -> frozenset[FilesetName]:
        return frozenset(self.definitions)

    @cached_property
    def property_names(self) -> frozenset[PropertyName]:
        """Include the built-in identity alongside all declared properties."""
        return frozenset(name for definition in self.definitions.values() for name in definition.properties) | {
            IDENTITY_SELECTOR,
        }

    def model_copy(self, *, update: Mapping[str, object] | None = None, deep: bool = False) -> Self:
        catalog = super().model_copy(update=update, deep=deep)
        if update and "definitions" in update:
            # Pydantic copies cached properties even when their inputs change.
            catalog.__dict__.pop("fileset_names", None)
            catalog.__dict__.pop("property_names", None)
        return catalog

    def validation_context(self, *, in_fileset: bool) -> SelectionValidationContext:
        return SelectionValidationContext(
            fileset_names=self.fileset_names, property_names=self.property_names, in_fileset=in_fileset
        )

    def candidates_for_properties(
        self, constraints: Mapping[PropertyName, PropertyConstraint]
    ) -> Iterator[FilesetName]:
        """Yield possible matches in declaration order without evaluating any fileset."""
        for fileset, definition in self.definitions.items():
            if all(
                constraint.may_match_template(definition.properties.get(name))
                for name, constraint in constraints.items()
                if name != IDENTITY_SELECTOR
            ):
                yield fileset
