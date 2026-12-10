from __future__ import annotations

import json
from collections.abc import Mapping

from llm_tool_cli.core.errors import EnvironmentErrors
from llm_tool_cli.core.result import Err, Ok, Result

from depmesh.filesets import errors
from depmesh.filesets.catalog import FilesetCatalog, FilesetDefinition
from depmesh.filesets.entities import (
    IDENTITY_SELECTOR,
    BindingGuarantee,
    FilesetName,
    PropertyName,
)
from depmesh.filesets.selections import SelectionExpression, SelectionValidationContext


def rule_selection_context(selection: SelectionExpression) -> str:
    description = json.dumps(
        selection.model_dump(mode="python"),
        sort_keys=True,
        default=lambda values: sorted(values, key=repr),
    )
    return f"rule selection {description}"


def validate_catalog(catalog: FilesetCatalog) -> Result[None]:
    """Validate fileset references, binding availability, and definition context without filesystem access."""
    problems: EnvironmentErrors = []
    fileset_names = frozenset(catalog.definitions)
    property_names = _property_names(catalog)
    graph: dict[FilesetName, frozenset[FilesetName]] = {}

    for name, definition in catalog.definitions.items():
        context = SelectionValidationContext(
            fileset_names=fileset_names,
            property_names=property_names,
            in_fileset=True,
            location=f"fileset `{name}`",
        )
        result = definition.selection.validate_in_context(context)
        if result.is_err():
            problems.extend(result.unwrap_err())
        problems.extend(_template_errors(name, definition))
        graph[name] = definition.selection.referenced_filesets()

    problems.extend(_cycle_errors(graph))
    return Err(problems) if problems else Ok(None)


def validate_rule_selection(catalog: FilesetCatalog, selection: SelectionExpression) -> Result[None]:
    """Validate a single rule endpoint against a validated catalog, independently of the other endpoint."""
    context = SelectionValidationContext(
        fileset_names=frozenset(catalog.definitions),
        property_names=_property_names(catalog),
        in_fileset=False,
        location=rule_selection_context(selection),
    )
    result = selection.validate_in_context(context)
    problems = result.unwrap_err() if result.is_err() else []
    availability = selection.binding_availability()
    unguaranteed = tuple(
        sorted(name for name, guarantee in availability.items() if guarantee is BindingGuarantee.possible)
    )
    if unguaranteed:
        problems.append(
            errors.UnguaranteedSelectionBindings(
                context=context.location,
                bindings=unguaranteed,
            )
        )
    return Err(problems) if problems else Ok(None)


def _property_names(catalog: FilesetCatalog) -> frozenset[PropertyName]:
    return frozenset(name for definition in catalog.definitions.values() for name in definition.properties) | {
        IDENTITY_SELECTOR,
    }


def _template_errors(fileset: FilesetName, definition: FilesetDefinition) -> EnvironmentErrors:
    problems: EnvironmentErrors = []
    availability = definition.selection.binding_availability()
    for property_name, template in definition.properties.items():
        references = template.references()
        required = {name for name, optional in references if not optional}
        for name in sorted({name for name, _ in references}):
            guarantee = availability.get(name)
            if guarantee is None:
                reason = "is not supplied by the selection"
            elif name in required and guarantee is not BindingGuarantee.guaranteed:
                reason = "is not guaranteed by every matching alternative"
            else:
                continue
            problems.append(
                errors.InvalidTemplateBinding(
                    fileset=fileset,
                    property_name=property_name,
                    binding=name,
                    reason=reason,
                )
            )
    return problems


def _cycle_errors(graph: Mapping[FilesetName, frozenset[FilesetName]]) -> EnvironmentErrors:
    problems: EnvironmentErrors = []
    completed: set[FilesetName] = set()
    chain: list[FilesetName] = []

    def visit(name: FilesetName) -> None:
        if name in chain:
            problems.append(errors.CircularFilesetReference(cycle=tuple(chain[chain.index(name) :] + [name])))
            return
        if name in completed:
            return
        chain.append(name)
        for reference in sorted(graph[name]):
            if reference in graph:
                visit(reference)
        chain.pop()
        completed.add(name)

    for fileset in graph:
        visit(fileset)
    return problems
