"""Named filesets and shared selection expressions."""

from depmesh.filesets.bindings import Bindings, SelectionMatches, SelectionPartition
from depmesh.filesets.catalog import FilesetCatalog, FilesetDefinition
from depmesh.filesets.context import file_state
from depmesh.filesets.discovery import FilesetDiscovery, discover_fileset, discover_selection
from depmesh.filesets.matching import (
    is_fileset_member,
    match_selection,
    resolve_fileset_properties,
    resolve_member_properties,
)
from depmesh.filesets.properties import PropertyDefinitions, PropertyTemplate
from depmesh.filesets.selections import (
    DifferenceSelection,
    ExactPathSelection,
    FilesetSelection,
    GlobSelection,
    IntersectionSelection,
    PropertySelection,
    Selection,
    SelectionExpression,
    SelectionValidationContext,
    UnionSelection,
)
from depmesh.filesets.selections.inputs import SelectionInput
from depmesh.filesets.validation import (
    validate_catalog,
    validate_fixed_groups,
    validate_physical_selectors,
    validate_rule_selection,
)

__all__ = [
    "Bindings",
    "DifferenceSelection",
    "ExactPathSelection",
    "FilesetCatalog",
    "FilesetDefinition",
    "FilesetDiscovery",
    "FilesetSelection",
    "GlobSelection",
    "IntersectionSelection",
    "PropertyDefinitions",
    "PropertySelection",
    "PropertyTemplate",
    "Selection",
    "SelectionExpression",
    "SelectionInput",
    "SelectionMatches",
    "SelectionPartition",
    "SelectionValidationContext",
    "UnionSelection",
    "discover_fileset",
    "discover_selection",
    "file_state",
    "is_fileset_member",
    "match_selection",
    "resolve_fileset_properties",
    "resolve_member_properties",
    "validate_catalog",
    "validate_fixed_groups",
    "validate_physical_selectors",
    "validate_rule_selection",
]
