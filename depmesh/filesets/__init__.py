"""Named filesets and shared selection expressions."""

from depmesh.filesets.bindings import Bindings, SelectionMatches, SelectionPartition
from depmesh.filesets.catalog import FilesetCatalog, FilesetDefinition
from depmesh.filesets.context import file_state, read_file_digests
from depmesh.filesets.discovery import FilesetDiscovery, discover_selection
from depmesh.filesets.matching import FilesetMatcher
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
    "FilesetMatcher",
    "FilesetSelection",
    "GlobSelection",
    "IntersectionSelection",
    "PropertyDefinitions",
    "PropertySelection",
    "PropertyTemplate",
    "Selection",
    "SelectionExpression",
    "SelectionMatches",
    "SelectionPartition",
    "SelectionValidationContext",
    "UnionSelection",
    "discover_selection",
    "file_state",
    "read_file_digests",
    "validate_catalog",
    "validate_fixed_groups",
    "validate_physical_selectors",
    "validate_rule_selection",
]
