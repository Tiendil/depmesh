from __future__ import annotations

from typing import Annotated, ClassVar

import pydantic
from llm_tool_cli.core.entities import ExitCode
from llm_tool_cli.paths import ProjectPathId

from depmesh.core import errors as core_errors
from depmesh.filesets.entities import (
    BindingName,
    Bindings,
    FilesetName,
    PropertyName,
)


class EnvironmentError(core_errors.EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.configuration_error
    code: str = "fileset_error"


class UnknownFileset(EnvironmentError):
    code: str = "unknown_fileset"
    message: str = "{error.context}: unknown fileset `{error.fileset}`"
    ways_to_fix: list[str] = ["Declare the referenced fileset or use an existing fileset name."]
    context: str
    fileset: FilesetName


class CircularFilesetReference(EnvironmentError):
    code: str = "circular_fileset_reference"
    message: str = "circular fileset reference: {error.cycle}"
    ways_to_fix: list[str] = ["Change the fileset references to remove the cycle."]
    cycle: tuple[FilesetName, ...]


class UnknownProperty(EnvironmentError):
    code: str = "unknown_property"
    message: str = "{error.context}: unknown property `{error.property_name}`"
    ways_to_fix: list[str] = ["Declare the property in a fileset or use an existing property name."]
    context: str
    property_name: PropertyName


class InvalidSelection(EnvironmentError):
    code: str = "invalid_selection"
    message: str = "{error.context}: {error.reason}"
    ways_to_fix: list[str] = ["Use a selection form allowed in this context."]
    context: str
    reason: str


class InvalidExclusionBindings(EnvironmentError):
    code: str = "invalid_exclusion_bindings"
    message: str = "{error.context}: exclusion uses bindings not guaranteed by its inclusion: {error.bindings}"
    ways_to_fix: list[str] = ["Guarantee these bindings in the inclusion operand or remove them from the exclusion."]
    context: str
    bindings: tuple[BindingName, ...]


class InvalidTemplateBinding(EnvironmentError):
    code: str = "invalid_template_binding"
    message: str = (
        "fileset `{error.fileset}`, property `{error.property_name}`: binding `{error.binding}` {error.reason}"
    )
    ways_to_fix: list[str] = [
        "Reference a binding supplied by the selection. Use an optional reference if it is not guaranteed."
    ]
    fileset: FilesetName
    property_name: PropertyName
    binding: BindingName
    reason: str


class UnguaranteedSelectionBindings(EnvironmentError):
    code: str = "unguaranteed_selection_bindings"
    message: str = "{error.context}: bindings not guaranteed by every matching alternative: {error.bindings}"
    ways_to_fix: list[str] = ["Supply each named binding in every alternative of the rule endpoint."]
    context: str
    bindings: tuple[BindingName, ...]


class AmbiguousSelection(EnvironmentError):
    code: str = "ambiguous_selection"
    message: str = (
        "ambiguous match for `{error.identity}` in {error.context}: "
        "conflicting bindings {error.first} and {error.second}"
    )
    ways_to_fix: list[str] = ["Make overlapping alternatives agree on relevant bindings, or narrow the selection."]
    identity: ProjectPathId
    context: str
    first: Bindings
    second: Bindings


class RequiredPropertyBinding(EnvironmentError):
    code: str = "required_property_binding"
    message: str = (
        "file `{error.identity}` in fileset `{error.fileset}`: property `{error.property_name}` "
        "requires a nonempty binding `{error.binding}` in template `{error.template}`"
    )
    ways_to_fix: list[str] = ["Supply a nonempty value for the binding or make the template reference optional."]
    identity: ProjectPathId
    fileset: FilesetName
    property_name: PropertyName
    binding: BindingName
    template: Annotated[str, pydantic.StringConstraints(strict=True, strip_whitespace=False)]
