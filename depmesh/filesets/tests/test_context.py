from __future__ import annotations

import os
from pathlib import Path

import pytest
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from pytest_mock import MockerFixture

from depmesh.domain.entities import FileState
from depmesh.filesets import Bindings, PropertyTemplate, SelectionContext, errors, file_state
from depmesh.filesets.context import validate_known_fileset
from depmesh.filesets.entities import FilesetName, ResolvedProperties
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    difference,
    exact,
    glob,
    make_bindings,
    make_files,
    make_selection_partition,
    make_valid_catalog,
    reference,
    workspace_scope,
)


class TestValidateKnownFileset:
    def test_declared_name_is_valid(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/a.py")))

        with workspace_scope(catalog):
            assert validate_known_fileset(FilesetName("subject")).unwrap() is None

    def test_unknown_name_is_error(self) -> None:
        with workspace_scope():
            assert validate_known_fileset(FilesetName("absent")).unwrap_err() == [
                errors.UnknownFileset(fileset=FilesetName("absent"))
            ]


@pytest.mark.usefixtures("project_settings")
class TestFileState:
    @pytest.mark.parametrize(
        ("identity", "expected"),
        [
            ("@/a.py", FileState.present),
            ("@/missing.py", FileState.missing),
            ("@/a.py/child", FileState.missing),
            ("@/directory.py", None),
            ("@/", None),
        ],
    )
    def test_distinguishes_regular_files_missing_paths_and_directories(
        self, tmp_path: Path, identity: str, expected: FileState | None
    ) -> None:
        make_files(tmp_path, "a.py")
        (tmp_path / "directory.py").mkdir()
        path = ProjectPathId(identity)

        assert file_state(path).unwrap() == expected

    def test_broken_symlink_is_rejected(self, tmp_path: Path) -> None:
        (tmp_path / "link.py").symlink_to(tmp_path / "missing.py")

        assert file_state(ProjectPathId("@/link.py")).is_err(InvalidProjectPath)

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO creation is unavailable.")
    def test_nonregular_entry_has_no_state(self, tmp_path: Path) -> None:
        os.mkfifo(tmp_path / "pipe.py")

        assert file_state(ProjectPathId("@/pipe.py")).unwrap() is None

    def test_propagates_access_failure(self, tmp_path: Path, mocker: MockerFixture) -> None:
        original_lstat = Path.lstat

        def lstat(path: Path) -> os.stat_result:
            if path == tmp_path / "locked.py":
                raise PermissionError("permission denied")
            return original_lstat(path)

        mocker.patch.object(Path, "lstat", autospec=True, side_effect=lstat)

        assert file_state(ProjectPathId("@/locked.py")).is_err(PathResolutionFailed)


@pytest.mark.usefixtures("project_settings")
class TestSelectionContext:
    def test_match_fileset__reads_workspace_when_matching(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/a.py")))
        context = SelectionContext()

        with workspace_scope(catalog):
            assert context.match_fileset(FilesetName("subject"), ProjectPathId("@/a.py")).unwrap() == Bindings()

    @pytest.mark.parametrize(
        ("identity", "expected"), [("@/src/api.py", make_bindings(package="")), ("@/other.py", None)]
    )
    def test_match_fileset__projects_template_bindings_without_rendering(
        self, identity: str, expected: Bindings | None
    ) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))
        path = ProjectPathId(identity)

        with workspace_scope(catalog):
            context = SelectionContext()
            assert context.match_fileset(FilesetName("subject"), path).unwrap() == expected

    def test_match_fileset__reports_nested_ambiguity_without_changing_parent_scope(self) -> None:
        catalog = make_valid_catalog(
            subject=define(reference("source")), source=define(ambiguous_selection(), module="{module}")
        )
        path = ProjectPathId("@/src/library/storage/operations.py")

        with workspace_scope(catalog):
            context = SelectionContext()
            with error_scope("rule selection", environment=True):
                (failure,) = context.match_fileset(FilesetName("subject"), path).unwrap_err()
                (following,) = validate_known_fileset(FilesetName("absent")).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.scope == ("rule selection", "fileset `subject`", "fileset `source`", "union")
        assert following.scope == ("rule selection",)

    @pytest.mark.parametrize(
        ("identity", "expected"), [("@/src/api.py", {"target": "@/src/api.py"}), ("@/other.py", None)]
    )
    def test_resolve_fileset_properties__renders_only_members(
        self, identity: str, expected: ResolvedProperties | None
    ) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{*module}.py"), target="@/src/./{module}.py"))
        path = ProjectPathId(identity)

        with workspace_scope(catalog):
            context = SelectionContext()
            assert context.resolve_fileset_properties(FilesetName("subject"), path).unwrap() == expected

    def test_resolve_fileset_properties__propagates_render_error(self) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))
        path = ProjectPathId("@/src/api.py")

        with workspace_scope(catalog):
            context = SelectionContext()
            result = context.resolve_fileset_properties(FilesetName("subject"), path)

        assert result.is_err(errors.RequiredPropertyBinding)

    def test_resolve_fileset_properties__propagates_matching_error(self) -> None:
        catalog = make_valid_catalog(subject=define(ambiguous_selection(), module="{module}"))
        path = ProjectPathId("@/src/library/storage/operations.py")

        with workspace_scope(catalog):
            context = SelectionContext()
            assert context.resolve_fileset_properties(FilesetName("subject"), path).is_err(errors.AmbiguousSelection)

    def test_discover_fileset_matches__groups_relevant_bindings_without_rendering(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/api.py", "src/other.py", "src/core/api.py", "src/core/other.py", "src/excluded.py")
        catalog = make_valid_catalog(
            subject=define(
                difference(glob("@/src/{**package}/{*module}.py"), exact("@/src/excluded.py")), package="{package}"
            )
        )
        fileset = FilesetName("subject")

        with workspace_scope(catalog):
            context = SelectionContext()
            assert context.match_fileset(fileset, ProjectPathId("@/src/api.py")).unwrap() == make_bindings(package="")
            assert context.discover_fileset_matches(fileset).unwrap().partitions == (
                make_selection_partition("@/src/api.py", "@/src/other.py", package=""),
                make_selection_partition("@/src/core/api.py", "@/src/core/other.py", package="core"),
            )
            assert context.match_fileset(fileset, ProjectPathId("@/src/core/api.py")).unwrap() == make_bindings(
                package="core"
            )

    def test_discover_fileset_matches__propagates_discovery_error(self) -> None:
        with workspace_scope(make_valid_catalog(subject=define(glob("@/../*.py")))):
            context = SelectionContext()
            assert context.discover_fileset_matches(FilesetName("subject")).is_err(InvalidProjectPath)

    def test_discover_fileset_matches__reports_nested_ambiguity_without_changing_parent_scope(
        self, tmp_path: Path
    ) -> None:
        make_files(tmp_path, "src/library/storage/operations.py")
        catalog = make_valid_catalog(
            subject=define(reference("source")), source=define(ambiguous_selection(), module="{module}")
        )

        with workspace_scope(catalog):
            context = SelectionContext()
            with error_scope("rule selection", environment=True):
                (failure,) = context.discover_fileset_matches(FilesetName("subject")).unwrap_err()
                (following,) = validate_known_fileset(FilesetName("absent")).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.scope == ("rule selection", "fileset `subject`", "fileset `source`", "union")
        assert following.scope == ("rule selection",)

    def test_discover_fileset__renders_once_per_binding_group_then_regroups_complete_properties(
        self, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        make_files(tmp_path, "tests/first/test_api.py", "tests/first/nested/test_api.py", "tests/second/test_api.py")
        catalog = make_valid_catalog(
            subject=define(glob("@/tests/{*case}/**/test_{*module}.py"), target="@/src/{case}/../{module}.py")
        )
        render_spy = mocker.spy(PropertyTemplate, "render")

        with workspace_scope(catalog):
            context = SelectionContext()
            (partition,) = context.discover_fileset(FilesetName("subject")).unwrap()

        assert partition.properties == {"target": "@/src/api.py"}
        assert partition.files.filenames == frozenset(
            {"@/tests/first/test_api.py", "@/tests/first/nested/test_api.py", "@/tests/second/test_api.py"}
        )
        assert render_spy.call_count == 2

    def test_discover_fileset__render_error_reports_smallest_filename_in_binding_group(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/z.py", "src/a.py")
        catalog = make_valid_catalog(subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))

        with workspace_scope(catalog):
            context = SelectionContext()
            (failure,) = context.discover_fileset(FilesetName("subject")).unwrap_err()

        assert isinstance(failure, errors.RequiredPropertyBinding)
        assert failure.scope == ("fileset `subject`", "file `@/src/a.py`", "property `package`")
