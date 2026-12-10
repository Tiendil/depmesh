from __future__ import annotations

from llm_tool_cli.core.entities import ExitCode
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import errors
from depmesh.filesets.entities import BindingName, FilesetName, PropertyName
from depmesh.filesets.tests.make import make_bindings


class TestAmbiguousSelection:
    def test_as_record__identifies_conflicting_assignments_and_context(self) -> None:
        error = errors.AmbiguousSelection(
            identity=ProjectPathId("@/src/a.py"),
            context="fileset `subject`",
            first=make_bindings(M="library"),
            second=make_bindings(M="storage"),
        )

        record = error.as_record()

        assert error.cli_exit_code == ExitCode.configuration_error
        assert record["code"] == "ambiguous_selection"
        assert record["identity"] == "@/src/a.py"
        assert record["context"] == "fileset `subject`"
        assert record["first"] == {"M": "library"}
        assert record["second"] == {"M": "storage"}
        assert "@/src/a.py" in error.format_message()
        assert "library" in error.format_message()
        assert "storage" in error.format_message()


class TestRequiredPropertyBinding:
    def test_as_record__identifies_failed_property_template_reference(self) -> None:
        error = errors.RequiredPropertyBinding(
            identity=ProjectPathId("@/src/a.py"),
            fileset=FilesetName("subject"),
            property_name=PropertyName("module"),
            binding=BindingName("M"),
            template="  ffun.{M}  ",
        )

        record = error.as_record()

        assert error.cli_exit_code == ExitCode.configuration_error
        assert record["code"] == "required_property_binding"
        assert record["identity"] == "@/src/a.py"
        assert record["fileset"] == "subject"
        assert record["property_name"] == "module"
        assert record["binding"] == "M"
        assert record["template"] == "  ffun.{M}  "
        assert "in template `  ffun.{M}  `" in error.format_message()
