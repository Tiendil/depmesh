"""Named filesets and shared selection expressions."""

from depmesh.filesets.catalog import FilesetCatalog, FilesetDefinition
from depmesh.filesets.matching import MatchContext, is_fileset_member, match_selection, resolve_fileset_properties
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
from depmesh.filesets.validation import validate_catalog, validate_rule_selection

__all__ = [
    "DifferenceSelection",
    "ExactPathSelection",
    "FilesetCatalog",
    "FilesetDefinition",
    "FilesetSelection",
    "GlobSelection",
    "IntersectionSelection",
    "MatchContext",
    "PropertyDefinitions",
    "PropertySelection",
    "PropertyTemplate",
    "Selection",
    "SelectionExpression",
    "SelectionValidationContext",
    "UnionSelection",
    "is_fileset_member",
    "match_selection",
    "resolve_fileset_properties",
    "validate_catalog",
    "validate_rule_selection",
]
