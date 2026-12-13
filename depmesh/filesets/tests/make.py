from __future__ import annotations

from pathlib import Path

from llm_tool_cli.paths import FileGlobPattern, ProjectPathId, ProjectRootPath

from depmesh.filesets import (
    Bindings,
    DifferenceSelection,
    ExactPathSelection,
    FilesetCatalog,
    FilesetDefinition,
    FilesetSelection,
    GlobSelection,
    IntersectionSelection,
    PropertySelection,
    PropertyTemplate,
    SelectionContext,
    SelectionExpression,
    SelectionPartition,
    SelectionValidationContext,
    UnionSelection,
    validate_catalog,
)
from depmesh.filesets.entities import (
    IDENTITY_SELECTOR,
    BindingName,
    BindingText,
    DeclaredPropertyName,
    FilesetName,
    FileStates,
    LiteralConstraint,
    MissingValue,
    PropertyConstraint,
    PropertyName,
    PropertyValue,
    VariableConstraint,
)


def exact(path: str) -> ExactPathSelection:
    return ExactPathSelection(path=ProjectPathId(path))


def glob(pattern: str) -> GlobSelection:
    return GlobSelection(pattern=FileGlobPattern(pattern))


def reference(name: str) -> FilesetSelection:
    return FilesetSelection(fileset=FilesetName(name))


def literal(*values: str | MissingValue) -> LiteralConstraint:
    return LiteralConstraint(
        values=frozenset(PropertyValue(value) if isinstance(value, str) else value for value in values)
    )


def variable(name: str, *, optional: bool = False) -> VariableConstraint:
    return VariableConstraint(name=BindingName(name), optional=optional)


def select(fileset: str | None, **properties: PropertyConstraint) -> PropertySelection:
    return PropertySelection(
        fileset=FilesetName(fileset) if fileset is not None else None,
        properties={PropertyName(name): constraint for name, constraint in properties.items()},
    )


def union(*alternatives: SelectionExpression) -> UnionSelection:
    return UnionSelection(alternatives=alternatives)


def intersection(*operands: SelectionExpression) -> IntersectionSelection:
    return IntersectionSelection(operands=operands)


def difference(include: SelectionExpression, exclude: SelectionExpression) -> DifferenceSelection:
    return DifferenceSelection(include=include, exclude=exclude)


def define(selection: SelectionExpression, **properties: str) -> FilesetDefinition:
    return FilesetDefinition(
        selection=selection,
        properties={DeclaredPropertyName(name): PropertyTemplate(template) for name, template in properties.items()},
    )


def make_catalog(**definitions: FilesetDefinition) -> FilesetCatalog:
    return FilesetCatalog(definitions={FilesetName(name): definition for name, definition in definitions.items()})


def make_valid_catalog(**definitions: FilesetDefinition) -> FilesetCatalog:
    catalog = make_catalog(**definitions)
    validate_catalog(catalog).unwrap()
    return catalog


def make_files(root: Path, *filenames: str) -> None:
    for filename in filenames:
        path = root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


def make_selection_context(
    root: Path,
    catalog: FilesetCatalog | None = None,
) -> SelectionContext:
    return SelectionContext(root=ProjectRootPath(root), catalog=make_valid_catalog() if catalog is None else catalog)


def ambiguous_selection() -> UnionSelection:
    return union(glob("@/src/{*module}/**/*.py"), glob("@/src/*/{*module}/*.py"))


def make_bindings(**values: str | MissingValue) -> Bindings:
    return Bindings(
        {BindingName(name): BindingText(value) if isinstance(value, str) else value for name, value in values.items()}
    )


def make_selection_partition(
    *present_filenames: str, missing_filenames: tuple[str, ...] = (), **values: str | MissingValue
) -> SelectionPartition:
    return SelectionPartition(
        bindings=make_bindings(**values),
        files=FileStates(
            present_filenames=(ProjectPathId(filename) for filename in present_filenames),
            missing_filenames=(ProjectPathId(filename) for filename in missing_filenames),
        ),
    )


def make_selection_validation_context(
    *,
    filesets: tuple[str, ...] = (),
    properties: tuple[str, ...] = (),
    in_fileset: bool = False,
) -> SelectionValidationContext:
    return SelectionValidationContext(
        fileset_names=frozenset(FilesetName(name) for name in filesets),
        property_names=frozenset(PropertyName(name) for name in properties) | {IDENTITY_SELECTOR},
        in_fileset=in_fileset,
    )
