"""Selection expressions and their common discovery, evaluation, and validation interface."""

from collections.abc import Mapping

from depmesh.filesets.selections.base import FilesetDescriptor, Selection, SelectionRoot, SelectionValidationContext
from depmesh.filesets.selections.command import CommandInput, CommandSelection
from depmesh.filesets.selections.difference import DifferenceSelection
from depmesh.filesets.selections.exact_path import ExactPathSelection
from depmesh.filesets.selections.fileset import FilesetSelection
from depmesh.filesets.selections.git import GitInput, GitSelection, parse_git_input
from depmesh.filesets.selections.glob import GlobSelection
from depmesh.filesets.selections.intersection import IntersectionSelection
from depmesh.filesets.selections.property import PropertySelection
from depmesh.filesets.selections.union import UnionSelection

# Only a fileset definition can declare a source. Expressions refer to it by name.
SourceInput = CommandInput | GitInput
FilesetSource = CommandSelection | GitSelection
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


def parse_source_input(value: Mapping[str, object]) -> SourceInput | None:
    """Validate only the declared source, leaving expression syntax to the caller."""
    if "command" in value:
        return CommandInput.model_validate(value)
    if "git" in value:
        return parse_git_input(value)
    return None


__all__ = [
    "CommandSelection",
    "DifferenceSelection",
    "ExactPathSelection",
    "FilesetDescriptor",
    "FilesetSelection",
    "FilesetSource",
    "GitSelection",
    "GlobSelection",
    "IntersectionSelection",
    "PropertySelection",
    "Selection",
    "SelectionExpression",
    "SelectionRoot",
    "SelectionValidationContext",
    "SourceInput",
    "UnionSelection",
    "parse_source_input",
]
