from __future__ import annotations

import json

from llm_tool_cli.core.entities import ExitCode
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.entities import MISSING, BindingName, FilesetName, PropertyName
from depmesh.filesets.tests.make import literal, make_bindings, select, variable


class TestDescribeScope:
    def test_named_fileset_is_identified(self) -> None:
        assert errors.describe_scope(FilesetName("subject")) == "fileset `subject`"

    def test_equivalent_property_maps_and_literal_choices_have_stable_description(self) -> None:
        first = select(None, module=literal("zeta", MISSING, "alpha"), kind=literal("test", "code"))
        second = select(None, kind=literal("code", "test"), module=literal("alpha", "zeta", MISSING))

        context = errors.describe_scope(first)

        assert context == errors.describe_scope(second)
        description = json.loads(context.removeprefix("rule selection "))
        assert description["properties"]["module"]["values"] == ["alpha", "zeta", []]
        assert description["properties"]["kind"]["values"] == ["code", "test"]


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


class TestAmbiguousSelection:
    def test_from_conflict__describes_scope_and_sorts_binding_maps(self) -> None:
        identity = ProjectPathId("@/a.py")
        scope = select(None, kind=variable("Z"), module=variable("A", optional=True))
        first = make_bindings(Z="", A=MISSING)
        second = make_bindings(Z="code", A="library")

        error = errors.AmbiguousSelection.from_conflict(identity, scope, first.values, second.values)

        assert error.identity == identity
        assert error.context == errors.describe_scope(scope)
        assert error.first == first.values
        assert error.second == second.values
        assert "conflicting bindings {'A': MissingValue(), 'Z': ''} and {'A': 'library', 'Z': 'code'}" in (
            error.format_message()
        )

    def test_as_record__identifies_conflicting_assignments_and_context(self) -> None:
        identity = ProjectPathId("@/src/a.py")
        error = errors.AmbiguousSelection(
            identity=identity,
            context="fileset `subject`",
            first=make_bindings(M="library").values,
            second=make_bindings(M="storage").values,
        )

        record = error.as_record()

        assert error.cli_exit_code == ExitCode.configuration_error
        assert record["code"] == "ambiguous_selection"
        assert record["identity"] == identity
        assert record["context"] == "fileset `subject`"
        assert record["first"] == {"M": "library"}
        assert record["second"] == {"M": "storage"}
        assert f"`{identity}`" in error.format_message()
        assert "conflicting bindings {'M': 'library'} and {'M': 'storage'}" in error.format_message()

    def test_as_record__distinguishes_missing_and_empty_binding_values(self) -> None:
        error = errors.AmbiguousSelection(
            identity=ProjectPathId("@/a.py"),
            context="fileset `subject`",
            first=make_bindings(M=MISSING).values,
            second=make_bindings(M="").values,
        )

        record = error.as_record()

        assert record["first"] == {"M": []}
        assert record["second"] == {"M": ""}
        assert "conflicting bindings {'M': MissingValue()} and {'M': ''}" in error.format_message()


class TestRequiredPropertyBinding:
    def test_as_record__identifies_failed_property_template_reference(self) -> None:
        identity = ProjectPathId("@/src/a.py")
        error = errors.RequiredPropertyBinding(
            identity=identity,
            fileset=FilesetName("subject"),
            property_name=PropertyName("module"),
            binding=BindingName("M"),
            template="  ffun.{M}  ",
        )

        record = error.as_record()

        assert error.cli_exit_code == ExitCode.configuration_error
        assert record["code"] == "required_property_binding"
        assert record["identity"] == identity
        assert record["fileset"] == "subject"
        assert record["property_name"] == "module"
        assert record["binding"] == "M"
        assert record["template"] == "  ffun.{M}  "
        assert f"`{identity}`" in error.format_message()
        assert "in template `  ffun.{M}  `" in error.format_message()
