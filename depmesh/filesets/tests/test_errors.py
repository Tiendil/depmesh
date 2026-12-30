from __future__ import annotations

import json

import pytest
from llm_tool_cli.core.entities import ExitCode
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.entities import (
    MISSING,
    BindingName,
    FilesetName,
    OperandStep,
    PhysicalSelectorKey,
    PhysicalSelectorOccurrence,
    PropertyName,
    SelectionLocation,
    SelectorStep,
    fileset_owner,
)
from depmesh.filesets.tests.make import make_bindings


class TestEmptySelectionPartition:
    def test_str__identifies_bindings_and_missing_filenames(self) -> None:
        error = errors.EmptySelectionPartition(details={"bindings": make_bindings(M="library").values})

        assert "bindings {'M': 'library'}" in str(error)
        assert "must contain filenames" in str(error)


class TestEmptyFilesetPartition:
    def test_str__identifies_fileset_and_missing_filenames(self) -> None:
        error = errors.EmptyFilesetPartition(details={"fileset": FilesetName("readme")})

        assert "'readme'" in str(error)
        assert "must contain filenames" in str(error)


class TestUncoalescedSelectionPartitions:
    def test_str__identifies_equal_binding_assignments(self) -> None:
        error = errors.UncoalescedSelectionPartitions(details={"bindings": make_bindings(M="library").values})

        assert "identical bindings {'M': 'library'}" in str(error)
        assert "must be coalesced" in str(error)


class TestOverlappingSelectionPartitions:
    def test_str__identifies_filename_in_multiple_partitions(self) -> None:
        error = errors.OverlappingSelectionPartitions(details={"filename": ProjectPathId("@/src/a.py")})

        assert "must have disjoint filenames" in str(error)
        assert "'@/src/a.py' belongs to multiple partitions" in str(error)


class TestGlobEnumerationMismatch:
    def test_str__identifies_file_and_glob(self) -> None:
        error = errors.GlobEnumerationMismatch(
            details={"pattern": "@/src/{*module}.py", "identity": ProjectPathId("@/src/api.md")}
        )

        assert "Enumerated file '@/src/api.md'" in str(error)
        assert "does not match glob '@/src/{*module}.py'" in str(error)


class TestFileReadFailed:
    def test_as_record__reports_path_and_reason_without_private_cause(self) -> None:
        error = errors.FileReadFailed(path=ProjectPathId("@/file"), reason="permission denied").with_cause(
            PermissionError("private cause")
        )

        record = error.as_record()

        assert error.cli_exit_code == ExitCode.environment_error
        assert record["code"] == "file_read_failed"
        assert record["path"] == "@/file"
        assert record["reason"] == "permission denied"
        assert "cause" not in record
        assert "@/file" in error.format_message()
        assert "permission denied" in error.format_message()


class TestDuplicatePhysicalSelector:
    def test_from_occurrences__renders_fileset_and_nested_operand_locations(self) -> None:
        path = ProjectPathId("@/README.md")
        key = PhysicalSelectorKey(f"path:{path}")
        selector = SelectorStep("exact path", path)
        first = PhysicalSelectorOccurrence(
            key=key,
            location=SelectionLocation(fileset_owner(FilesetName("readme")), steps=()).add(selector),
        )
        nested_location = (
            SelectionLocation(fileset_owner(FilesetName("docs")), steps=())
            .add(OperandStep("union", 1))
            .add(OperandStep("difference", 0))
            .add(selector)
        )
        second = PhysicalSelectorOccurrence(key=key, location=nested_location)

        error = errors.DuplicatePhysicalSelector.from_occurrences(iter((first, second)))

        assert error.locations == (
            "fileset `readme` > exact path `@/README.md`",
            "fileset `docs` > union[1] > difference[0] > exact path `@/README.md`",
        )


class TestRepeatedFixedGroup:
    def test_format_message__keeps_reuse_guidance_separate_from_locations(self) -> None:
        locations = ("fileset `docs`", "rule `(a | b) - c => d` (`links`) > source > difference[0]")
        error = errors.RepeatedFixedGroup(locations=locations)

        assert error.cli_exit_code == ExitCode.configuration_error
        assert error.code == "repeated_fixed_group"
        message = error.format_message()
        assert "\n  ".join(locations) in message
        reuse, capture = error.ways_to_fix
        assert "one named fileset" in reuse
        assert "scoped property selectors" in capture
        assert reuse not in message
        assert capture not in message


class TestDuplicatePropertyCopy:
    @pytest.mark.parametrize(("optional", "reference"), [(False, "{M}"), (True, "{M?}")])
    def test_format_message__identifies_properties_and_reference(self, optional: bool, reference: str) -> None:
        error = errors.DuplicatePropertyCopy(
            binding=BindingName("M"),
            optional=optional,
            properties=(PropertyName("module"), PropertyName("module_name")),
        )

        assert error.reference == reference
        assert error.cli_exit_code == ExitCode.configuration_error
        assert error.code == "duplicate_property_copy"
        message = error.format_message()
        assert f"`{reference}`" in message
        assert "'module'" in message
        assert "'module_name'" in message


class TestRenamedPropertyCopy:
    def test_format_message__identifies_both_property_names(self) -> None:
        error = errors.RenamedPropertyCopy(
            property_name=PropertyName("module_name"), source_property=PropertyName("module")
        )

        assert error.cli_exit_code == ExitCode.configuration_error
        assert error.code == "renamed_property_copy"
        message = error.format_message()
        assert "`module`" in message
        assert "`module_name`" in message


class TestAmbiguousSelection:
    def test_from_conflict__captures_scope_and_sorts_binding_maps(self) -> None:
        identity = ProjectPathId("@/a.py")
        first = make_bindings(Z="", A=MISSING)
        second = make_bindings(Z="code", A="library")

        with error_scope("rule selection", environment=True):
            error = errors.AmbiguousSelection.from_conflict(identity, first.values, second.values)

        assert error.identity == identity
        assert error.scope == ("rule selection",)
        assert error.first == first.values
        assert error.second == second.values
        assert "conflicting bindings {'A': MissingValue(), 'Z': ''} and {'A': 'library', 'Z': 'code'}" in (
            error.format_message()
        )

    def test_as_record__identifies_conflicting_assignments_and_scope(self) -> None:
        identity = ProjectPathId("@/src/a.py")
        error = errors.AmbiguousSelection(
            identity=identity,
            scope=("fileset `subject`",),
            first=make_bindings(M="library").values,
            second=make_bindings(M="storage").values,
        )

        record = error.as_record()

        assert error.cli_exit_code == ExitCode.configuration_error
        assert record["code"] == "ambiguous_selection"
        assert record["identity"] == identity
        assert record["scope"] == ["fileset `subject`"]
        assert record["first"] == {"M": "library"}
        assert record["second"] == {"M": "storage"}
        assert f"`{identity}`" in error.format_message()
        assert "conflicting bindings {'M': 'library'} and {'M': 'storage'}" in error.format_message()

    def test_as_record__distinguishes_missing_and_empty_binding_values(self) -> None:
        error = errors.AmbiguousSelection(
            identity=ProjectPathId("@/a.py"),
            first=make_bindings(M=MISSING).values,
            second=make_bindings(M="").values,
        )

        record = error.as_record()

        assert record["first"] == {"M": []}
        assert record["second"] == {"M": ""}
        assert "conflicting bindings {'M': MissingValue()} and {'M': ''}" in error.format_message()


class TestRequiredPropertyBinding:
    def test_as_record__identifies_failed_property_template_reference(self) -> None:
        error = errors.RequiredPropertyBinding(
            scope=("fileset `subject`", "file `@/src/a.py`", "property `module`"),
            binding=BindingName("M"),
            template="ffun.{M}",
        )

        record = error.as_record()

        assert error.cli_exit_code == ExitCode.configuration_error
        assert record["code"] == "required_property_binding"
        assert record["scope"] == ["fileset `subject`", "file `@/src/a.py`", "property `module`"]
        assert record["binding"] == "M"
        assert record["template"] == "ffun.{M}"
        assert "template `ffun.{M}`" in error.format_message()
        assert "binding `M`" in error.format_message()


class TestInvalidPathEncoding:
    def test_as_record__identifies_the_line_with_invalid_utf8(self) -> None:
        error = errors.InvalidPathEncoding(line=3)

        assert error.cli_exit_code == ExitCode.environment_error
        record = error.as_record()
        assert record["code"] == "invalid_path_encoding"
        assert record["line"] == 3
        assert "UTF-8" in error.format_message()
        assert error.ways_to_fix


class TestInvalidSelectedPath:
    def test_as_record__identifies_the_line_and_original_path(self) -> None:
        error = errors.InvalidSelectedPath(line=2, path="../file")

        assert error.cli_exit_code == ExitCode.environment_error
        record = error.as_record()
        assert record["code"] == "invalid_selected_path"
        assert record["line"] == 2
        assert record["path"] == "../file"
        assert "../file" in error.format_message()
        assert error.ways_to_fix

    def test_as_record__escapes_carriage_returns_in_paths(self) -> None:
        path = "invalid\rpath"
        error = errors.InvalidSelectedPath(line=2, path=path)

        assert error.as_record()["path"] == json.dumps(path)
        assert error.path == path


class TestFilesetCommandStartFailed:
    def test_as_record__identifies_the_fileset_and_reason(self) -> None:
        error = errors.FilesetCommandStartFailed(scope=("fileset `changes`",), reason="access denied")

        assert error.cli_exit_code == ExitCode.environment_error
        record = error.as_record()
        assert record["code"] == "fileset_command_start_failed"
        assert record["scope"] == ["fileset `changes`"]
        assert record["reason"] == "access denied"
        assert "access denied" in error.format_message()


class TestFilesetCommandFailed:
    def test_as_record__includes_exit_code_and_stderr(self) -> None:
        error = errors.FilesetCommandFailed(scope=("fileset `changes`",), returncode=3, stderr="reason\n")

        assert error.cli_exit_code == ExitCode.environment_error
        record = error.as_record()
        assert record["code"] == "fileset_command_failed"
        assert record["scope"] == ["fileset `changes`"]
        assert record["returncode"] == 3
        assert record["stderr"] == json.dumps("reason\n")
        assert error.stderr == "reason\n"
        assert "exit code 3" in error.format_message()
        assert "reason" in error.format_message()


class TestInvalidFilesetExpression:
    def test_as_record__preserves_the_reason(self) -> None:
        error = errors.InvalidFilesetExpression(reason="Expected an operand at line 2, column 1")

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert (record["code"], record["reason"]) == ("invalid_fileset_expression", error.reason)
        assert error.reason in error.format_message()
        assert error.ways_to_fix


class TestUnknownFilesetArgument:
    def test_as_record__identifies_the_requested_fileset(self) -> None:
        error = errors.UnknownFilesetArgument(fileset=FilesetName("Changes.v-2"))

        assert error.cli_exit_code == ExitCode.invalid_arguments
        record = error.as_record()
        assert record["code"] == "unknown_fileset_argument"
        assert record["fileset"] == "Changes.v-2"
        assert "`Changes.v-2`" in error.format_message()
        assert error.ways_to_fix
