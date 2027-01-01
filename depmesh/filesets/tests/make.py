from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import (
    Bindings,
    DifferenceSelection,
    ExactPathSelection,
    FilesetCache,
    FilesetCatalog,
    FilesetDefinition,
    FilesetSelection,
    FilesetSource,
    GlobSelection,
    IntersectionSelection,
    PropertySelection,
    PropertyTemplate,
    SelectionExpression,
    SelectionPartition,
    SelectionValidationContext,
    UnionSelection,
    fileset_cache,
    validate_catalog,
    validate_fixed_groups,
    validate_physical_selectors,
)
from depmesh.filesets.entities import (
    IDENTITY_SELECTOR,
    BindingName,
    BindingText,
    DeclaredPropertyName,
    FilesetName,
    LiteralConstraint,
    MissingValue,
    PropertyConstraint,
    PropertyName,
    PropertyValue,
    SelectionLocation,
    VariableConstraint,
    fileset_owner,
)
from depmesh.policies.entities import DEFAULT_PROCESSOR_PROMPT_TEMPLATE, JobCount
from depmesh.workspace import Workspace, workspace


def exact(path: str) -> ExactPathSelection:
    return ExactPathSelection(path=ProjectPathId(path))


def glob(pattern: str) -> GlobSelection:
    return GlobSelection(pattern=pattern)


def reference(name: str) -> FilesetSelection:
    return FilesetSelection(fileset=FilesetName(name))


def literal(*values: str | MissingValue) -> LiteralConstraint:
    return LiteralConstraint(
        values=frozenset(PropertyValue(value) if isinstance(value, str) else value for value in values)
    )


def variable(name: str, *, optional: bool = False) -> VariableConstraint:
    """Build a required $name constraint or the optional $name? form."""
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


def define(selection: SelectionExpression | FilesetSource, **properties: str) -> FilesetDefinition:
    return FilesetDefinition(
        selection=selection,
        properties={DeclaredPropertyName(name): PropertyTemplate(template) for name, template in properties.items()},
    )


def make_catalog(**definitions: FilesetDefinition) -> FilesetCatalog:
    return FilesetCatalog(definitions={FilesetName(name): definition for name, definition in definitions.items()})


def make_valid_catalog(**definitions: FilesetDefinition) -> FilesetCatalog:
    catalog = make_catalog(**definitions)
    validate_catalog(catalog).unwrap()
    validate_physical_selectors(catalog).unwrap()
    validate_fixed_groups(
        (definition.selection, SelectionLocation(fileset_owner(name), steps=()))
        for name, definition in catalog.definitions.items()
    ).unwrap()
    return catalog


def make_files(root: Path, *filenames: str) -> None:
    for filename in filenames:
        path = root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


@contextmanager
def workspace_scope(catalog: FilesetCatalog | None = None) -> Iterator[FilesetCache]:
    """Use a fresh empty catalog when the test supplies no filesets."""
    compiled_workspace = Workspace(
        catalog=make_catalog() if catalog is None else catalog,
        relations=(),
        statuses={},
        policies={},
        jobs=JobCount(1),
        obsolete_pending_retention=timedelta(days=1),
        processor_prompt_template=DEFAULT_PROCESSOR_PROMPT_TEMPLATE,
    )
    with workspace.scope(compiled_workspace), fileset_cache.scope(FilesetCache()):
        yield fileset_cache.get()


def ambiguous_selection() -> UnionSelection:
    return union(glob("@/src/{*module}/**/*.py"), glob("@/src/*/{*module}/*.py"))


def make_catalog_with_competing_failures() -> FilesetCatalog:
    """For @/src/api.py the required package capture is empty and the later reference binds two module names."""
    return make_valid_catalog(
        ambiguous=define(union(glob("@/src/{*module}"), glob("@/src/{*module}.py")), module="{module}"),
        source=define(glob("@/src/{**package}/api.py"), package="{package}"),
        subject=define(union(select("source", package=literal("core")), reference("ambiguous"))),
    )


def make_bindings(**values: str | MissingValue) -> Bindings:
    return Bindings(
        {BindingName(name): BindingText(value) if isinstance(value, str) else value for name, value in values.items()}
    )


def make_selection_partition(*filenames: str, **values: str | MissingValue) -> SelectionPartition:
    return SelectionPartition(
        bindings=make_bindings(**values),
        files=frozenset(ProjectPathId(filename) for filename in filenames),
    )


def make_selection_validation_context(
    *,
    filesets: tuple[str, ...] = (),
    properties: tuple[str, ...] = (),
    in_fileset: bool = False,
) -> SelectionValidationContext:
    """Start with a rule context containing only the built-in identity property."""
    return SelectionValidationContext(
        fileset_names=frozenset(FilesetName(name) for name in filesets),
        property_names=frozenset(PropertyName(name) for name in properties) | {IDENTITY_SELECTOR},
        in_fileset=in_fileset,
    )
