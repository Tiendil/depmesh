from __future__ import annotations

from collections.abc import Iterable
from typing import ClassVar, Self

import pydantic
from llm_tool_cli.core.entities import ExitCode
from llm_tool_cli.paths import ProjectPathId

from depmesh.core import errors as core_errors
from depmesh.filesets.entities import BindingMap, BindingName, FilesetName, PhysicalSelectorOccurrence, PropertyName


class InternalError(core_errors.InternalError):
    """Root for internal fileset failures."""


class EmptySelectionPartition(InternalError):
    message_template = "Selection partition with bindings {bindings!r} must contain filenames."


class EmptyFilesetPartition(InternalError):
    message_template = "Fileset partition for {fileset!r} must contain filenames."


class UncoalescedSelectionPartitions(InternalError):
    message_template = "Selection partitions with identical bindings {bindings!r} must be coalesced."


class OverlappingSelectionPartitions(InternalError):
    message_template = (
        "Selection partitions must have disjoint filenames; {filename!r} belongs to multiple partitions."
    )


class GlobEnumerationMismatch(InternalError):
    message_template = "Enumerated file {identity!r} does not match glob {pattern!r}."


class EnvironmentError(core_errors.EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.configuration_error
    code: str = "fileset_error"


class FileReadFailed(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.environment_error
    code: str = "file_read_failed"
    message: str = "could not read file `{error.path}` ({error.reason})"
    ways_to_fix: list[str] = ["Check that the file still exists and that you have permission to read it."]
    path: ProjectPathId
    reason: str


class UnknownFileset(EnvironmentError):
    code: str = "unknown_fileset"
    message: str = "unknown fileset `{error.fileset}`"
    ways_to_fix: list[str] = ["Declare the referenced fileset or use an existing fileset name."]
    fileset: FilesetName


class UnknownFilesetArgument(UnknownFileset):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.invalid_arguments
    code: str = "unknown_fileset_argument"
    message: str = "Unknown fileset `{error.fileset}`."
    ways_to_fix: list[str] = ["Choose a name listed by `depmesh filesets list`."]


class InvalidFilesetExpression(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.invalid_arguments
    code: str = "invalid_fileset_expression"
    message: str = "Invalid fileset expression ({error.reason})."
    ways_to_fix: list[str] = [
        "Use a fileset name or a selection expression such as '@/src/**'. See `depmesh skill configuration`."
    ]
    reason: core_errors.DiagnosticText


class CircularFilesetReference(EnvironmentError):
    code: str = "circular_fileset_reference"
    message: str = "circular fileset reference: {error.cycle}"
    ways_to_fix: list[str] = ["Change the fileset references to remove the cycle."]
    cycle: tuple[FilesetName, ...]


class DuplicatePhysicalSelector(EnvironmentError):
    code: str = "duplicate_physical_selector"
    message: str = "duplicate physical selector declared at {error.locations}"
    ways_to_fix: list[str] = [
        "Declare the selector in one named fileset and reference it at the other locations.",
        "Expose capture-derived values as properties and bind them with scoped property selectors.",
    ]
    locations: tuple[str, ...]

    @classmethod
    def from_occurrences(cls, occurrences: Iterable[PhysicalSelectorOccurrence]) -> Self:
        return cls(locations=tuple(occurrence.location.format_diagnostic() for occurrence in occurrences))


class RepeatedFixedGroup(EnvironmentError):
    code: str = "repeated_fixed_group"
    message: str = "repeated fixed group at\n  {error.formatted_locations}"
    ways_to_fix: list[str] = [
        "Define the group in one named fileset and reference it at the other locations.",
        "If you need captured values, expose them as properties and bind them with scoped property selectors.",
    ]
    locations: tuple[str, ...]

    @property
    def formatted_locations(self) -> str:
        return "\n  ".join(self.locations)


class UnknownProperty(EnvironmentError):
    code: str = "unknown_property"
    message: str = "unknown property `{error.property_name}`"
    ways_to_fix: list[str] = ["Declare the property in a fileset or use an existing property name."]
    property_name: PropertyName


class InvalidSelection(EnvironmentError):
    code: str = "invalid_selection"
    message: str = "{error.reason}"
    ways_to_fix: list[str] = ["Use a selection form allowed in this context."]
    reason: str


class InvalidExclusionBindings(EnvironmentError):
    code: str = "invalid_exclusion_bindings"
    message: str = "exclusion uses bindings not guaranteed by its inclusion: {error.bindings}"
    ways_to_fix: list[str] = ["Guarantee these bindings in the inclusion operand or remove them from the exclusion."]
    bindings: tuple[BindingName, ...]


class InvalidTemplateBinding(EnvironmentError):
    code: str = "invalid_template_binding"
    message: str = "binding `{error.binding}` {error.reason}"
    ways_to_fix: list[str] = [
        "Reference a binding supplied by the selection. Use an optional reference if it is not guaranteed."
    ]
    binding: BindingName
    reason: str


class DuplicatePropertyCopy(EnvironmentError):
    code: str = "duplicate_property_copy"
    message: str = "properties {error.properties} directly copy the same reference `{error.reference}`"
    ways_to_fix: list[str] = ["Use one property name for each direct binding reference."]
    binding: BindingName
    optional: bool
    properties: tuple[PropertyName, ...]

    @property
    def reference(self) -> str:
        suffix = "?" if self.optional else ""
        return f"{{{self.binding}{suffix}}}"


class RenamedPropertyCopy(EnvironmentError):
    code: str = "renamed_property_copy"
    message: str = (
        "property `{error.property_name}` directly copies `{error.source_property}` and must use that property's name"
    )
    ways_to_fix: list[str] = ["Declare the direct copy under the selected property name."]
    property_name: PropertyName
    source_property: PropertyName


class UnguaranteedSelectionBindings(EnvironmentError):
    code: str = "unguaranteed_selection_bindings"
    message: str = "bindings not guaranteed by every matching alternative: {error.bindings}"
    ways_to_fix: list[str] = ["Supply each named binding in every alternative of the rule endpoint."]
    bindings: tuple[BindingName, ...]


class AmbiguousSelection(EnvironmentError):
    code: str = "ambiguous_selection"
    message: str = "ambiguous match for `{error.identity}`: conflicting bindings {error.first} and {error.second}"
    ways_to_fix: list[str] = ["Make overlapping alternatives agree on relevant bindings, or narrow the selection."]
    identity: ProjectPathId
    first: BindingMap
    second: BindingMap

    @classmethod
    def from_conflict(
        cls,
        identity: ProjectPathId,
        first: BindingMap,
        second: BindingMap,
    ) -> AmbiguousSelection:
        return cls(
            identity=identity,
            first=dict(sorted(first.items())),
            second=dict(sorted(second.items())),
        )


class RequiredPropertyBinding(EnvironmentError):
    code: str = "required_property_binding"
    message: str = "template `{error.template}` requires a nonempty binding `{error.binding}`"
    ways_to_fix: list[str] = ["Supply a nonempty value for the binding or make the template reference optional."]
    binding: BindingName
    template: pydantic.StrictStr


class FilesetCommandStartFailed(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.environment_error
    code: str = "fileset_command_start_failed"
    message: str = "could not start the command ({error.reason})"
    ways_to_fix: list[str] = ["Check the executable path, permissions and arguments from the configuration root."]
    reason: core_errors.DiagnosticText


class FilesetCommandFailed(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.environment_error
    code: str = "fileset_command_failed"
    message: str = "command failed with exit code {error.returncode} (stderr {error.stderr!r})"
    ways_to_fix: list[str] = ["Run the command from the configuration root and fix the reported failure."]
    returncode: int
    stderr: core_errors.DiagnosticText


class InvalidPathEncoding(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.environment_error
    code: str = "invalid_path_encoding"
    message: str = "path on line {error.line} is not valid UTF-8"
    ways_to_fix: list[str] = ["Encode the path list as UTF-8."]
    line: int


class InvalidSelectedPath(EnvironmentError):
    cli_exit_code: ClassVar[ExitCode] = ExitCode.environment_error
    code: str = "invalid_selected_path"
    message: str = "invalid project path {error.path!r} on line {error.line}"
    ways_to_fix: list[str] = [
        "Supply one nonempty path per line, relative to the configuration root or starting with `@/`.",
        "Keep paths inside the configuration root. Omit a trailing `/` except for `@/`.",
        "Use LF or CRLF line endings and omit NUL bytes.",
    ]
    line: int
    path: core_errors.DiagnosticText
