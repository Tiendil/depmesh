"""Named fileset definitions and their catalog."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

import pydantic
from llm_tool_cli.core.entities import BaseEntity
from llm_tool_cli.core.result import Result
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets.bindings import Bindings, SelectionMatches
from depmesh.filesets.entities import BindingName, FilesetName
from depmesh.filesets.properties import PropertyDefinitions
from depmesh.filesets.selections import SelectionExpression

if TYPE_CHECKING:
    from depmesh.filesets.discovery import FilesetDiscovery
    from depmesh.filesets.matching import FilesetMatcher


class FilesetDefinition(BaseEntity):
    selection: SelectionExpression
    properties: PropertyDefinitions = pydantic.Field(default_factory=dict)

    def relevant_binding_names(self) -> frozenset[BindingName]:
        """Return the binding names needed to resolve this fileset's properties."""
        return frozenset(name for template in self.properties.values() for name, _ in template.references())

    def match(self, matcher: FilesetMatcher, identity: ProjectPathId) -> Result[Bindings | None]:
        """Match a file using the bindings relevant to this fileset's properties."""
        return self.selection.match(matcher, identity, self.relevant_binding_names())

    def discover_matches(self, discovery: FilesetDiscovery) -> Result[SelectionMatches]:
        """Discover members using the bindings relevant to this fileset's properties."""
        return self.selection.discover_matches(discovery, self.relevant_binding_names())


class FilesetCatalog(BaseEntity):
    definitions: Mapping[FilesetName, FilesetDefinition] = pydantic.Field(default_factory=dict)
