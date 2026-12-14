from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths import ProjectGlobPattern, ProjectPathId
from llm_tool_cli.paths.errors import FilesUnreadable, InvalidProjectPath
from pytest_mock import MockerFixture

from depmesh.filesets import Bindings, FilesetDiscovery, SelectionMatches, errors
from depmesh.filesets.entities import (
    BindingGuarantee,
    BindingName,
    FilesetName,
    PhysicalSelectorKey,
    PhysicalSelectorOccurrence,
    SelectionLocation,
    SelectorStep,
    fileset_owner,
)
from depmesh.filesets.selections import GlobSelection
from depmesh.filesets.tests.make import (
    glob,
    make_bindings,
    make_files,
    make_selection_partition,
    make_selection_validation_context,
)


@pytest.mark.usefixtures("project_settings")
class TestGlobSelection:
    @pytest.mark.parametrize("pattern", ["@/src/{**package}/{*module}.py", "src/{**package}/{*module}.py"])
    def test_discover_matches__groups_regular_files_without_relevant_captures(
        self, tmp_path: Path, pattern: str, mocker: MockerFixture
    ) -> None:
        make_files(tmp_path, "src/root.py", "src/.hidden/file.py", "src/.dot.py", "src/skip.txt", "other/a.py")
        (tmp_path / "src/directory.py").mkdir()
        (tmp_path / "src/link.py").symlink_to(tmp_path / "src/root.py")
        (tmp_path / "src/linked").symlink_to(tmp_path / "other")
        discovery = FilesetDiscovery()
        match_spy = mocker.spy(ProjectGlobPattern, "match")

        assert glob(pattern).discover_matches(discovery, frozenset({BindingName("unused")})).unwrap().partitions == (
            make_selection_partition("@/src/root.py", "@/src/.hidden/file.py", "@/src/.dot.py"),
        )
        assert match_spy.call_count == 0

    def test_discover_matches__groups_by_relevant_captures_including_empty_text(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/root.py", "src/a/one.py", "src/a/two.py", "src/b/one.py")
        discovery = FilesetDiscovery()
        selection = glob("@/src/{**package}/{*module}.py")

        assert selection.discover_matches(discovery, frozenset({BindingName("package")})).unwrap().partitions == (
            make_selection_partition("@/src/a/one.py", "@/src/a/two.py", package="a"),
            make_selection_partition("@/src/b/one.py", package="b"),
            make_selection_partition("@/src/root.py", package=""),
        )

    @pytest.mark.parametrize("pattern", ["@/missing/**/*.py", "@/missing.py"])
    def test_discover_matches__no_existing_match(self, pattern: str) -> None:
        discovery = FilesetDiscovery()

        assert glob(pattern).discover_matches(discovery, frozenset()).unwrap() == SelectionMatches()

    def test_discover_matches__rejects_explicit_symlink_prefix(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/a.py")
        (tmp_path / "link").symlink_to(tmp_path / "src")
        discovery = FilesetDiscovery()

        assert glob("@/link/**/*.py").discover_matches(discovery, frozenset()).is_err(InvalidProjectPath)

    def test_discover_matches__propagates_enumeration_error(self, mocker: MockerFixture) -> None:
        discovery = FilesetDiscovery()
        mocker.patch.object(Path, "iterdir", side_effect=PermissionError("cannot enumerate"))

        assert glob("@/*.py").discover_matches(discovery, frozenset()).is_err(FilesUnreadable)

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
        self, identity: str, relevant: tuple[str, ...], expected: Bindings | None
    ) -> None:
        path = ProjectPathId(identity)
        selection = glob("@/src/{**package}/{*module}.py")

        result = selection.match(path, frozenset(BindingName(name) for name in relevant))

        assert result.unwrap() == expected

    def test_binding_availability__captures_are_guaranteed(self) -> None:
        selection = glob("@/src/{**package}/{*module}.py")

        assert selection.binding_availability() == {
            BindingName("package"): BindingGuarantee.guaranteed,
            BindingName("module"): BindingGuarantee.guaranteed,
        }

    def test_binding_availability__omits_captures_removed_by_normalization(self) -> None:
        selection = glob("src/{*removed}/../{*module}.py")

        assert selection.binding_availability() == {BindingName("module"): BindingGuarantee.guaranteed}

    def test_binding_sources__yields_normalized_captures_without_property_names(self) -> None:
        selection = glob("src/{*removed}/../{**package}/{*module}.py")

        assert set(selection.binding_sources()) == {(BindingName("package"), None), (BindingName("module"), None)}

    def test_binding_sources__uncaptured_glob_has_no_sources(self) -> None:
        assert list(glob("@/src/*.py").binding_sources()) == []

    @pytest.mark.parametrize("pattern", ["@/src/*.py", "@/src/{*module}.py"])
    def test_is_fixed_operand__independent_of_captures(self, pattern: str) -> None:
        assert glob(pattern).is_fixed_operand()

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            ("@/src/{*part}*.py", "@/src/*{*part}.py"),
            ("@/src/{*one}.py", "@/src/{*two}.py"),
        ],
        ids=["capture_positions", "capture_names"],
    )
    def test_comparison_key__retains_capture_declarations(self, first: str, second: str) -> None:
        assert glob(first).comparison_key() != glob(second).comparison_key()

    def test_physical_selectors__locates_normalized_glob_and_uses_capture_free_key(self) -> None:
        selection = glob("src/./kind:{*module}.py")
        matcher = ProjectGlobPattern.parse("@/src/kind:*.py").unwrap().matcher()
        location = SelectionLocation(fileset_owner(FilesetName("source")))

        (occurrence,) = selection.physical_selectors(location)

        assert occurrence == PhysicalSelectorOccurrence(
            key=PhysicalSelectorKey(f"glob:{matcher.flags}:{matcher.pattern}"),
            location=SelectionLocation(location.owner, (SelectorStep("glob", "@/src/kind:{*module}.py"),)),
        )

    def test_validate_in_context__allows_glob_in_fileset(self) -> None:
        context = make_selection_validation_context(in_fileset=True)

        assert glob("@/src/*.py").validate_in_context(context).is_ok()

    def test_validate_in_context__rejects_glob_in_rule(self) -> None:
        context = make_selection_validation_context()

        assert glob("@/src/*.py").validate_in_context(context).unwrap_err() == [
            errors.InvalidSelection(reason="physical selections are not allowed in rules")
        ]

    def test_model_validate__normalizes_glob_and_preserves_literal_text(self) -> None:
        pattern = "src dir/./{**package}/test_{*module}.py "

        selection = GlobSelection.model_validate({"pattern": pattern})

        assert selection.pattern == "@/src dir/{**package}/test_{*module}.py "

    @pytest.mark.parametrize(
        "pattern",
        ["", "@/src/{*name", "@/src/{*1name}.py", "@/src/{*name}/{**name}.py", "@/../*.py", "/src/*.py"],
    )
    def test_model_validate__invalid_glob(self, pattern: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            GlobSelection.model_validate({"pattern": pattern})
