"""Selection expressions and their common discovery, evaluation, and validation interface."""

from depmesh.filesets.selections.base import Selection, SelectionValidationContext
from depmesh.filesets.selections.difference import DifferenceSelection
from depmesh.filesets.selections.exact_path import ExactPathSelection
from depmesh.filesets.selections.fileset import FilesetSelection
from depmesh.filesets.selections.glob import GlobSelection
from depmesh.filesets.selections.intersection import IntersectionSelection
from depmesh.filesets.selections.property import PropertySelection
from depmesh.filesets.selections.union import UnionSelection

SelectionExpression = (
    ExactPathSelection
    | GlobSelection
    | FilesetSelection
    | PropertySelection
    | UnionSelection
    | IntersectionSelection
    | DifferenceSelection
)

UnionSelection.model_rebuild(_types_namespace={"SelectionExpression": SelectionExpression})
IntersectionSelection.model_rebuild(_types_namespace={"SelectionExpression": SelectionExpression})
DifferenceSelection.model_rebuild(_types_namespace={"SelectionExpression": SelectionExpression})

__all__ = [
    "DifferenceSelection",
    "ExactPathSelection",
    "FilesetSelection",
    "GlobSelection",
    "IntersectionSelection",
    "PropertySelection",
    "Selection",
    "SelectionExpression",
    "SelectionValidationContext",
    "UnionSelection",
]
