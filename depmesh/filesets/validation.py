from __future__ import annotations

import itertools
from collections.abc import Iterable, Mapping

from llm_tool_cli.core.errors import EnvironmentErrors, error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error

from depmesh.filesets import errors
from depmesh.filesets.catalog import FilesetCatalog, FilesetDefinition
from depmesh.filesets.entities import (
    IDENTITY_SELECTOR,
    BindingGuarantee,
    BindingName,
    FilesetName,
    PhysicalSelectorKey,
    PhysicalSelectorOccurrence,
    PropertyName,
    SelectionLocation,
    StructuralSelectorKey,
    fileset_owner,
)
from depmesh.filesets.selections import SelectionExpression, SelectionValidationContext


def validate_catalog(catalog: FilesetCatalog) -> Result[None]:
    """Validate fileset references, selections, and property definitions without filesystem access."""
    problems: EnvironmentErrors = []
    context = SelectionValidationContext(
        fileset_names=frozenset(catalog.definitions),
        property_names=_property_names(catalog),
        in_fileset=True,
    )
    graph: dict[FilesetName, frozenset[FilesetName]] = {}

    for name, definition in catalog.definitions.items():
        with error_scope(f"fileset `{name}`", environment=True):
            result = definition.selection.validate_in_context(context)
            if result.is_err():
                problems.extend(result.unwrap_err())
            problems.extend(_template_errors(definition))
            if result.is_ok():
                problems.extend(_property_naming_errors(definition))
        graph[name] = definition.selection.referenced_filesets()

    problems.extend(_cycle_errors(graph))
    return Err(problems) if problems else Ok(None)


def validate_physical_selectors(catalog: FilesetCatalog) -> Result[None]:
    """Reject duplicate physical selectors declared in different filesets."""
    type OccurrencesByFileset = dict[FilesetName, list[PhysicalSelectorOccurrence]]

    by_selector: dict[PhysicalSelectorKey, OccurrencesByFileset] = {}
    for fileset, definition in catalog.definitions.items():
        for occurrence in definition.selection.physical_selectors(SelectionLocation(fileset_owner(fileset))):
            by_fileset = by_selector.setdefault(occurrence.key, {})
            by_fileset.setdefault(fileset, []).append(occurrence)

    problems: EnvironmentErrors = []
    for by_fileset in by_selector.values():
        if len(by_fileset) > 1:
            occurrences = itertools.chain.from_iterable(by_fileset.values())
            problems.append(errors.DuplicatePhysicalSelector.from_occurrences(occurrences))
    return Err(problems) if problems else Ok(None)


def validate_fixed_groups(selections: Iterable[tuple[SelectionExpression, SelectionLocation]]) -> Result[None]:
    """Reject repeated fixed groups across all declared selections without following references."""
    by_group: dict[StructuralSelectorKey, list[SelectionLocation]] = {}
    for selection, location in selections:
        for occurrence in selection.fixed_groups(location):
            by_group.setdefault(occurrence.key, []).append(occurrence.location)

    problems: EnvironmentErrors = [
        errors.RepeatedFixedGroup(locations=tuple(location.format_diagnostic() for location in locations))
        for locations in by_group.values()
        if len(locations) > 1
    ]
    return Err(problems) if problems else Ok(None)


@error_scope("rule selection", environment=True)
@unwrap_to_error
def validate_rule_selection(catalog: FilesetCatalog, selection: SelectionExpression) -> Result[None]:
    """Validate a single rule endpoint against a validated catalog, independently of the other endpoint."""
    context = SelectionValidationContext(
        fileset_names=frozenset(catalog.definitions),
        property_names=_property_names(catalog),
        in_fileset=False,
    )
    selection.validate_in_context(context).unwrap()
    availability = selection.binding_availability()
    unguaranteed = tuple(
        sorted(name for name, guarantee in availability.items() if guarantee is BindingGuarantee.possible)
    )
    if unguaranteed:
        return Err([errors.UnguaranteedSelectionBindings(bindings=unguaranteed)])
    return Ok(None)


def _property_names(catalog: FilesetCatalog) -> frozenset[PropertyName]:
    return frozenset(name for definition in catalog.definitions.values() for name in definition.properties) | {
        IDENTITY_SELECTOR,
    }


def _template_errors(definition: FilesetDefinition) -> EnvironmentErrors:
    problems: EnvironmentErrors = []
    availability = definition.selection.binding_availability()
    for property_name, template in definition.properties.items():
        with error_scope(f"property `{property_name}`", environment=True):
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
                problems.append(errors.InvalidTemplateBinding(binding=name, reason=reason))
    return problems


def _property_naming_errors(definition: FilesetDefinition) -> EnvironmentErrors:
    copies: dict[tuple[BindingName, bool], list[PropertyName]] = {}
    for property_name, template in definition.properties.items():
        reference = template.direct_reference()
        if reference is not None:
            copies.setdefault(reference, []).append(property_name)
    if not copies:
        return []

    binding_sources: dict[BindingName, set[PropertyName | None]] = {}
    for binding, source_property in definition.selection.binding_sources():
        binding_sources.setdefault(binding, set()).add(source_property)

    problems: EnvironmentErrors = []
    for (binding, optional), properties in copies.items():
        if len(properties) > 1:
            problems.append(
                errors.DuplicatePropertyCopy(binding=binding, optional=optional, properties=tuple(properties))
            )
        sources = binding_sources.get(binding)
        if sources is None or len(sources) != 1:
            continue
        (source_property,) = sources
        if source_property is not None:
            problems.extend(
                errors.RenamedPropertyCopy(property_name=name, source_property=source_property)
                for name in properties
                if name != source_property
            )
    return problems


def _cycle_errors(graph: Mapping[FilesetName, frozenset[FilesetName]]) -> EnvironmentErrors:
    problems: EnvironmentErrors = []
    completed: set[FilesetName] = set()
    for root in graph:
        if root in completed:
            continue
        positions = {root: 0}
        stack = [(root, iter(sorted(graph[root])))]
        while stack:
            name, references = stack[-1]
            reference = next(references, None)
            if reference is None:
                stack.pop()
                del positions[name]
                completed.add(name)
            elif reference in positions:
                cycle = tuple(fileset for fileset, _ in stack[positions[reference] :]) + (reference,)
                problems.append(errors.CircularFilesetReference(cycle=cycle))
            elif reference in graph and reference not in completed:
                positions[reference] = len(stack)
                stack.append((reference, iter(sorted(graph[reference]))))
    return problems
