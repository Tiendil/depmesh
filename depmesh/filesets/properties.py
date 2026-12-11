from __future__ import annotations

import re
from collections.abc import Mapping

import pydantic
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId, ProjectRootPath, normalize_path

from depmesh.filesets import errors
from depmesh.filesets.bindings import Bindings
from depmesh.filesets.entities import (
    MISSING,
    BindingName,
    DeclaredPropertyName,
    FilesetName,
    PropertyName,
    PropertyValue,
    ResolvedProperties,
)

REFERENCE_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(\?)?\}")


class PropertyTemplate(pydantic.RootModel[str]):
    model_config = pydantic.ConfigDict(
        frozen=True,
        strict=True,
        str_strip_whitespace=False,
        validate_default=True,
    )

    root: str

    def __str__(self) -> str:
        return self.root

    def references(self) -> tuple[tuple[BindingName, bool], ...]:
        """Return each referenced name and whether its reference is optional."""
        return tuple((BindingName(name), bool(optional)) for name, optional in REFERENCE_RE.findall(self.root))

    def render(
        self,
        bindings: Bindings,
        *,
        identity: ProjectPathId,
        fileset: FilesetName,
        property_name: PropertyName,
    ) -> Result[str | None]:
        """Check required bindings before rendering literal text.

        Return None if an optional binding is unbound or missing.
        """
        references = self.references()
        missing_required = sorted(
            {name for name, optional in references if not optional and bindings.get(name) in (None, MISSING, "")}
        )
        if missing_required:
            return Err(
                [
                    errors.RequiredPropertyBinding(
                        identity=identity,
                        fileset=fileset,
                        property_name=property_name,
                        binding=name,
                        template=self.root,
                    )
                    for name in missing_required
                ]
            )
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
    root: ProjectRootPath,
    identity: ProjectPathId,
    fileset: FilesetName,
    definitions: PropertyDefinitions,
    bindings: Bindings,
) -> Result[ResolvedProperties]:
    """Render one member's complete property map from its unambiguous match."""
    properties: dict[PropertyName, PropertyValue] = {}

    for property_name, template in definitions.items():
        value = template.render(
            bindings,
            identity=identity,
            fileset=fileset,
            property_name=property_name,
        ).unwrap()
        if value is None or value == "":
            continue
        if value.startswith("@/"):
            value = normalize_path(value, root).unwrap()
        properties[property_name] = PropertyValue(value)

    return Ok(properties)
