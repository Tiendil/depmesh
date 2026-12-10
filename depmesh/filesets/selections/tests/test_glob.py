from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.filesets import errors
from depmesh.filesets.entities import BindingGuarantee, BindingName, Bindings
from depmesh.filesets.selections import GlobSelection
from depmesh.filesets.tests.make import glob, make_bindings, make_match_context, make_selection_context


class TestGlobSelection:
    @pytest.mark.parametrize(
        ("identity", "relevant", "expected"),
        [
            ("@/src/api.py", ("package", "module"), make_bindings(package="", module="api")),
            ("@/src/core/api.py", ("module",), make_bindings(module="api")),
            ("@/src/core/api.py", (), {}),
            ("@/src/api.md", ("module",), None),
        ],
    )
    def test_match__returns_only_relevant_captures(
        self, tmp_path: Path, identity: str, relevant: tuple[str, ...], expected: Bindings | None
    ) -> None:
        context = make_match_context(tmp_path, identity)
        selection = glob("@/src/{**package}/{*module}.py")

        result = selection.match(context, frozenset(BindingName(name) for name in relevant))

        assert result.unwrap() == expected

    def test_match__propagates_invalid_glob_path(self, tmp_path: Path) -> None:
        context = make_match_context(tmp_path, "@/a.py")

        assert glob("@/../*.py").match(context, frozenset()).is_err(InvalidProjectPath)

    def test_binding_availability__captures_are_guaranteed(self) -> None:
        selection = glob("@/src/{**package}/{*module}.py")

        assert selection.binding_availability() == {
            BindingName("package"): BindingGuarantee.guaranteed,
            BindingName("module"): BindingGuarantee.guaranteed,
        }

    def test_validate_in_context__allows_glob_in_fileset(self) -> None:
        context = make_selection_context(in_fileset=True)

        assert glob("@/src/*.py").validate_in_context(context).is_ok()

    def test_validate_in_context__rejects_glob_in_rule(self) -> None:
        context = make_selection_context()

        assert glob("@/src/*.py").validate_in_context(context).unwrap_err() == [
            errors.InvalidSelection(context=context.location, reason="physical selections are not allowed in rules")
        ]

    def test_model_validate__preserves_literal_text_in_capture_glob(self) -> None:
        pattern = "@/src dir/{**package}/test_{*module}.py "

        assert GlobSelection.model_validate({"pattern": pattern}).pattern == pattern

    @pytest.mark.parametrize("pattern", ["", "@/src/{*name", "@/src/{*1name}.py", "@/src/{*name}/{**name}.py"])
    def test_model_validate__invalid_glob(self, pattern: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            GlobSelection.model_validate({"pattern": pattern})
