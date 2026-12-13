from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.paths.errors import FilesUnreadable, InvalidProjectPath
from pytest_mock import MockerFixture

from depmesh.filesets import Bindings, SelectionMatches, errors
from depmesh.filesets.entities import BindingGuarantee, BindingName
from depmesh.filesets.selections import GlobSelection
from depmesh.filesets.tests.make import (
    glob,
    make_bindings,
    make_files,
    make_selection_context,
    make_selection_partition,
    make_selection_validation_context,
)


class TestGlobSelection:
    @pytest.mark.parametrize("pattern", ["@/src/{**package}/{*module}.py", "src/{**package}/{*module}.py"])
    def test_discover_matches__groups_regular_files_without_relevant_captures(
        self, tmp_path: Path, pattern: str, mocker: MockerFixture
    ) -> None:
        make_files(tmp_path, "src/root.py", "src/.hidden/file.py", "src/.dot.py", "src/skip.txt", "other/a.py")
        (tmp_path / "src/directory.py").mkdir()
        (tmp_path / "src/link.py").symlink_to(tmp_path / "src/root.py")
        (tmp_path / "src/linked").symlink_to(tmp_path / "other")
        context = make_selection_context(tmp_path)
        match_spy = mocker.spy(GlobSelection, "match")

        assert glob(pattern).discover_matches(context, frozenset({BindingName("unused")})).unwrap().partitions == (
            make_selection_partition("@/src/root.py", "@/src/.hidden/file.py", "@/src/.dot.py"),
        )
        assert match_spy.call_count == 0

    def test_discover_matches__groups_by_relevant_captures_including_empty_text(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/root.py", "src/a/one.py", "src/a/two.py", "src/b/one.py")
        context = make_selection_context(tmp_path)
        selection = glob("@/src/{**package}/{*module}.py")

        assert selection.discover_matches(context, frozenset({BindingName("package")})).unwrap().partitions == (
            make_selection_partition("@/src/a/one.py", "@/src/a/two.py", package="a"),
            make_selection_partition("@/src/b/one.py", package="b"),
            make_selection_partition("@/src/root.py", package=""),
        )

    @pytest.mark.parametrize("pattern", ["@/missing/**/*.py", "@/missing.py"])
    def test_discover_matches__no_existing_match(self, tmp_path: Path, pattern: str) -> None:
        context = make_selection_context(tmp_path)

        assert glob(pattern).discover_matches(context, frozenset()).unwrap() == SelectionMatches()

    def test_discover_matches__rejects_explicit_symlink_prefix(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/a.py")
        (tmp_path / "link").symlink_to(tmp_path / "src")
        context = make_selection_context(tmp_path)

        assert glob("@/link/**/*.py").discover_matches(context, frozenset()).is_err(InvalidProjectPath)

    def test_discover_matches__propagates_enumeration_error(self, tmp_path: Path, mocker: MockerFixture) -> None:
        context = make_selection_context(tmp_path)
        mocker.patch.object(Path, "iterdir", side_effect=PermissionError("cannot enumerate"))

        assert glob("@/*.py").discover_matches(context, frozenset()).is_err(FilesUnreadable)

    @pytest.mark.parametrize(
        ("identity", "relevant", "expected"),
        [
            ("@/src/api.py", ("package", "module"), make_bindings(package="", module="api")),
            ("@/src/core/api.py", ("module",), make_bindings(module="api")),
            ("@/src/core/api.py", (), Bindings()),
            ("@/src/api.md", ("module",), None),
        ],
    )
    def test_match__returns_only_relevant_captures(
        self, tmp_path: Path, identity: str, relevant: tuple[str, ...], expected: Bindings | None
    ) -> None:
        path = ProjectPathId(identity)
        context = make_selection_context(tmp_path)
        selection = glob("@/src/{**package}/{*module}.py")

        result = selection.match(context, path, frozenset(BindingName(name) for name in relevant))

        assert result.unwrap() == expected

    def test_match__propagates_invalid_glob_path(self, tmp_path: Path) -> None:
        path = ProjectPathId("@/a.py")
        context = make_selection_context(tmp_path)

        assert glob("@/../*.py").match(context, path, frozenset()).is_err(InvalidProjectPath)

    def test_binding_availability__captures_are_guaranteed(self) -> None:
        selection = glob("@/src/{**package}/{*module}.py")

        assert selection.binding_availability() == {
            BindingName("package"): BindingGuarantee.guaranteed,
            BindingName("module"): BindingGuarantee.guaranteed,
        }

    def test_validate_in_context__allows_glob_in_fileset(self) -> None:
        context = make_selection_validation_context(in_fileset=True)

        assert glob("@/src/*.py").validate_in_context(context).is_ok()

    def test_validate_in_context__rejects_glob_in_rule(self) -> None:
        context = make_selection_validation_context()

        assert glob("@/src/*.py").validate_in_context(context).unwrap_err() == [
            errors.InvalidSelection(reason="physical selections are not allowed in rules")
        ]

    def test_model_validate__preserves_literal_text_in_capture_glob(self) -> None:
        pattern = "@/src dir/{**package}/test_{*module}.py"

        assert GlobSelection.model_validate({"pattern": pattern}).pattern == pattern

    @pytest.mark.parametrize("pattern", ["", "@/src/{*name", "@/src/{*1name}.py", "@/src/{*name}/{**name}.py"])
    def test_model_validate__invalid_glob(self, pattern: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            GlobSelection.model_validate({"pattern": pattern})
