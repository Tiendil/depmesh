"""Named filesets and shared selection expressions."""

from depmesh.filesets.bindings import Bindings, SelectionMatches, SelectionPartition
from depmesh.filesets.catalog import FilesetCatalog, FilesetDefinition
from depmesh.filesets.context import FilesetCache, discover_selection, file_state, fileset_cache, read_file_digests
from depmesh.filesets.properties import PropertyDefinitions, PropertyTemplate
from depmesh.filesets.selections import (
    CommandSelection,
    DifferenceSelection,
    ExactPathSelection,
    FilesetDescriptor,
    FilesetSelection,
    FilesetSource,
    GitSelection,
    GlobSelection,
    IntersectionSelection,
    PropertySelection,
    Selection,
    SelectionExpression,
    SelectionRoot,
    SelectionValidationContext,
    SourceInput,
    UnionSelection,
    parse_source_input,
)
from depmesh.filesets.sources import parse_selected_paths
from depmesh.filesets.validation import (
    validate_catalog,
    validate_fixed_groups,
    validate_physical_selectors,
    validate_rule_selection,
)

__all__ = [
    "Bindings",
    "CommandSelection",
    "DifferenceSelection",
    "ExactPathSelection",
    "FilesetCache",
    "FilesetCatalog",
    "FilesetDefinition",
    "FilesetDescriptor",
    "FilesetSelection",
    "FilesetSource",
    "GitSelection",
    "GlobSelection",
    "IntersectionSelection",
    "PropertyDefinitions",
    "PropertySelection",
    "PropertyTemplate",
    "Selection",
    "SelectionExpression",
    "SelectionMatches",
    "SelectionPartition",
    "SelectionRoot",
    "SelectionValidationContext",
    "SourceInput",
    "UnionSelection",
    "discover_selection",
    "file_state",
    "fileset_cache",
    "parse_selected_paths",
    "parse_source_input",
    "read_file_digests",
    "validate_catalog",
    "validate_fixed_groups",
    "validate_physical_selectors",
    "validate_rule_selection",
]
