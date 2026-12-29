from __future__ import annotations

import re
from collections.abc import Mapping

import pydantic
from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId, normalize_path

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings, SelectionMatches
from depmesh.filesets.entities import (
    MISSING,
    BindingName,
    DeclaredPropertyName,
    FilesetName,
    FilesetPartition,
    PropertyName,
    PropertyValue,
    ResolvedProperties,
    fileset_owner,
)

REFERENCE_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(\?)?\}")


class PropertyTemplate(pydantic.RootModel[str]):
    model_config = pydantic.ConfigDict(
        frozen=True,
        strict=True,
        validate_default=True,
    )

    root: str

    def __str__(self) -> str:
        return self.root

    def references(self) -> tuple[tuple[BindingName, bool], ...]:
        """Return each referenced name and whether its reference is optional."""
        return tuple((BindingName(name), bool(optional)) for name, optional in REFERENCE_RE.findall(self.root))

    def direct_reference(self) -> tuple[BindingName, bool] | None:
        """Return the binding reference when it occupies the entire template."""
        match = REFERENCE_RE.fullmatch(self.root)
        if match is None:
            return None
        return BindingName(match.group(1)), bool(match.group(2))

    def render(self, bindings: Bindings) -> Result[str | None]:
        """Check required bindings before rendering literal text.

        Return None if an optional binding is unbound or missing.
        """
        references = self.references()
        missing_required = sorted(
            {name for name, optional in references if not optional and bindings.get(name) in (None, MISSING, "")}
        )
        if missing_required:
            return Err([errors.RequiredPropertyBinding(binding=name, template=self.root) for name in missing_required])
        if any(optional and bindings.get(name) in (None, MISSING) for name, optional in references):
            return Ok(None)

        def substitute(match: re.Match[str]) -> str:
            value = bindings.get(BindingName(match.group(1)))
            # The required and optional reference checks guarantee string bindings.
            assert isinstance(value, str)
            return value

        return Ok(REFERENCE_RE.sub(substitute, self.root))


PropertyDefinitions = Mapping[DeclaredPropertyName, PropertyTemplate]


@unwrap_to_error
def resolve_property_map(
    definitions: PropertyDefinitions,
    bindings: Bindings,
) -> Result[ResolvedProperties]:
    """Render one member's complete property map from its unambiguous match."""
    properties: dict[PropertyName, PropertyValue] = {}

    for property_name, template in definitions.items():
        with error_scope(f"property `{property_name}`", environment=True):
            value = template.render(bindings).unwrap()
            if value is None or value == "":
                continue
            if value.startswith("@/"):
                value = normalize_path(value, project_config.get().project_dir).unwrap()
            properties[property_name] = PropertyValue(value)

    return Ok(properties)


@unwrap_to_error
def group_members(
    fileset: FilesetName, definitions: PropertyDefinitions, matches: SelectionMatches
) -> Result[tuple[FilesetPartition, ...]]:
    """Render properties once per binding group and combine equal property maps."""
    type PropertyMapKey = tuple[tuple[DeclaredPropertyName, PropertyValue], ...]

    groups: dict[PropertyMapKey, set[ProjectPathId]] = {}
    with error_scope(fileset_owner(fileset), environment=True):
        for partition in matches.partitions:
            with error_scope(f"file `{min(partition.files)}`", environment=True):
                properties = resolve_property_map(definitions, partition.bindings).unwrap()
            groups.setdefault(tuple(sorted(properties.items())), set()).update(partition.files)

    return Ok(
        tuple(
            FilesetPartition(fileset=fileset, properties=dict(key), files=frozenset(paths))
            for key, paths in sorted(groups.items())
        )
    )
