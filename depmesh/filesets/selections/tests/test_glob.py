from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.core.result import Err, Ok
from llm_tool_cli.paths import ProjectGlobPattern, ProjectPathId
from llm_tool_cli.paths.errors import FilesUnreadable
from pytest_mock import MockerFixture

from depmesh.domain.entities import FileState
from depmesh.filesets import Bindings, FilesetCache, SelectionMatches, errors, fileset_cache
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
    @pytest.mark.parametrize("relevant", [frozenset(), frozenset({BindingName("module")})])
    def test_discover_matches__excludes_paths_already_seen_as_missing_or_ineligible(
        self, tmp_path: Path, relevant: frozenset[BindingName]
    ) -> None:
        missing, directory = ProjectPathId("@/missing.py"), ProjectPathId("@/directory.py")
        existing, new = ProjectPathId("@/existing.py"), ProjectPathId("@/new.py")
        make_files(tmp_path, "existing.py")
        (tmp_path / "directory.py").mkdir()

        selection = glob("@/{*module}.py")

        with fileset_cache.scope(FilesetCache()):
            fileset_cache.get().ensure_file_states({missing, directory, existing}).unwrap()
            (tmp_path / "directory.py").rmdir()
            make_files(tmp_path, "missing.py", "directory.py", "new.py")

            assert selection.discover_matches(relevant).unwrap().paths == frozenset({existing, new})

        with fileset_cache.scope(FilesetCache()):
            assert selection.discover_matches(relevant).unwrap().paths == frozenset(
                {missing, directory, existing, new}
            )

    @pytest.mark.parametrize("relevant", [frozenset(), frozenset({BindingName("module")})])
    def test_discover_matches__registers_enumerated_paths_as_present(
        self, tmp_path: Path, relevant: frozenset[BindingName]
    ) -> None:
        make_files(tmp_path, "one.py", "two.py")

        with fileset_cache.scope(FilesetCache()):
            glob("@/{*module}.py").discover_matches(relevant).unwrap()

            for name in ("one.py", "two.py"):
                (tmp_path / name).unlink()
                assert fileset_cache.get().file_state(ProjectPathId(f"@/{name}")).unwrap() == FileState.present

    @pytest.mark.parametrize("pattern", ["@/src/{**package}/{*module}.py", "src/{**package}/{*module}.py"])
    def test_discover_matches__groups_regular_files_without_relevant_captures(
        self, tmp_path: Path, pattern: str, mocker: MockerFixture
    ) -> None:
        make_files(tmp_path, "src/root.py", "src/.hidden/file.py", "src/.dot.py", "src/skip.txt", "other/a.py")
        (tmp_path / "src/directory.py").mkdir()
        (tmp_path / "src/link.py").symlink_to(tmp_path / "src/root.py")
        (tmp_path / "src/linked").symlink_to(tmp_path / "other")
        (tmp_path / "src/missing.py").symlink_to(tmp_path / "absent.py")

        match_spy = mocker.spy(ProjectGlobPattern, "match")

        with fileset_cache.scope(FilesetCache()):
            assert glob(pattern).discover_matches(frozenset({BindingName("unused")})).unwrap().partitions == (
                make_selection_partition(
                    "@/src/root.py", "@/src/.hidden/file.py", "@/src/.dot.py", "@/src/link.py", "@/src/linked/a.py"
                ),
            )
        assert match_spy.call_count == 0

    def test_discover_matches__groups_by_relevant_captures_including_empty_text(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/root.py", "src/a/one.py", "src/a/two.py", "src/b/one.py")

        selection = glob("@/src/{**package}/{*module}.py")

        with fileset_cache.scope(FilesetCache()):
            assert selection.discover_matches(frozenset({BindingName("package")})).unwrap().partitions == (
                make_selection_partition("@/src/a/one.py", "@/src/a/two.py", package="a"),
                make_selection_partition("@/src/b/one.py", package="b"),
                make_selection_partition("@/src/root.py", package=""),
            )

    @pytest.mark.parametrize("pattern", ["@/missing/**/*.py", "@/missing.py"])
    def test_discover_matches__no_existing_match(self, pattern: str) -> None:

        with fileset_cache.scope(FilesetCache()):
            assert glob(pattern).discover_matches(frozenset()).unwrap() == SelectionMatches(())

    def test_discover_matches__keeps_explicit_symlink_prefix(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/a.py")
        (tmp_path / "link").symlink_to(tmp_path / "src")

        with fileset_cache.scope(FilesetCache()):
            assert glob("@/link/**/*.py").discover_matches(frozenset()).unwrap().partitions == (
                make_selection_partition("@/link/a.py"),
            )

    def test_discover_matches__propagates_enumeration_error(self, tmp_path: Path, mocker: MockerFixture) -> None:
        failure = FilesUnreadable(path=str(tmp_path), reason="permission denied")
        mocker.patch("depmesh.filesets.selections.glob.enumerate_project_files", return_value=Err([failure]))

        with fileset_cache.scope(FilesetCache()):
            assert glob("@/*.py").discover_matches(frozenset()).unwrap_err() == [failure]

    def test_discover_matches__raises_for_enumerated_file_outside_pattern(self, mocker: MockerFixture) -> None:
        selection = glob("src/./{*module}.py")
        identity = ProjectPathId("@/src/api.md")
        mocker.patch("depmesh.filesets.selections.glob.enumerate_project_files", return_value=Ok([identity]))

        with fileset_cache.scope(FilesetCache()), pytest.raises(errors.GlobEnumerationMismatch) as failure:
            selection.discover_matches(frozenset({BindingName("module")}))

        assert failure.value.details == {"pattern": "@/src/{*module}.py", "identity": identity}

    @pytest.mark.parametrize(
        ("identity", "relevant", "expected"),
        [
            ("@/src/api.py", ("package", "module"), make_bindings(package="", module="api")),
            ("@/src/core/api.py", ("module",), make_bindings(module="api")),
            ("@/src/core/api.py", (), Bindings({})),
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
        location = SelectionLocation(fileset_owner(FilesetName("source")), steps=())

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
        assert selection.model_dump(mode="json") == {"pattern": selection.pattern}

    def test_model_copy__deep_copy_preserves_captures(self) -> None:
        selection = glob("@/src/{*module}.py")
        relevant = frozenset({BindingName("module")})

        copied = selection.model_copy(deep=True)

        assert copied.match(ProjectPathId("@/src/api.py"), relevant).unwrap() == make_bindings(module="api")

    def test_replace__uses_new_pattern_without_changing_original(self) -> None:
        selection = glob("@/src/{*module}.py")
        relevant = frozenset({BindingName("module")})

        changed = selection.replace(pattern="@/tests/test_{*module}.py")

        assert changed.match(ProjectPathId("@/tests/test_api.py"), relevant).unwrap() == make_bindings(module="api")
        assert selection.match(ProjectPathId("@/src/api.py"), relevant).unwrap() == make_bindings(module="api")

    def test_model_validate__reuses_parsed_pattern_across_operations(
        self, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        identity = ProjectPathId("@/src/api.py")
        module = BindingName("module")
        relevant = frozenset({module})
        location = SelectionLocation(fileset_owner(FilesetName("source")), steps=())
        make_files(tmp_path, "src/api.py")
        selection = glob("src/./{*module}.py")
        parse_spy = mocker.spy(ProjectGlobPattern, "parse")

        for _ in range(2):
            assert selection.match(identity, relevant).unwrap() == make_bindings(module="api")
            assert selection.binding_availability() == {module: BindingGuarantee.guaranteed}
            assert list(selection.binding_sources()) == [(module, None)]
            selection.comparison_key()
            list(selection.physical_selectors(location))
            with fileset_cache.scope(FilesetCache()):
                assert selection.discover_matches(relevant).unwrap().partitions == (
                    make_selection_partition(identity, module="api"),
                )

        parse_spy.assert_not_called()

    @pytest.mark.parametrize(
        "pattern",
        ["", "@/src/{*name", "@/src/{*1name}.py", "@/src/{*name}/{**name}.py", "@/../*.py", "/src/*.py"],
    )
    def test_model_validate__invalid_glob(self, pattern: str) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            GlobSelection.model_validate({"pattern": pattern})

        (error,) = caught.value.errors()
        assert error["loc"] == ("pattern",)
        assert error["input"] == pattern
