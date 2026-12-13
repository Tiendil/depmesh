from __future__ import annotations

import os
from pathlib import Path

import pytest
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.paths import ProjectPathId, ProjectRootPath
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from pytest_mock import MockerFixture

from depmesh.domain.entities import FileState
from depmesh.filesets import Bindings, PropertyTemplate, errors, file_state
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
    make_selection_context,
    make_selection_partition,
    make_valid_catalog,
    reference,
)


class TestValidateKnownFileset:
    def test_declared_name_is_valid(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/a.py")))

        assert validate_known_fileset(catalog, FilesetName("subject")).unwrap() is None

    def test_unknown_name_is_error(self) -> None:
        assert validate_known_fileset(make_valid_catalog(), FilesetName("absent")).unwrap_err() == [
            errors.UnknownFileset(fileset=FilesetName("absent"))
        ]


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
        root = ProjectRootPath(tmp_path)
        path = ProjectPathId(identity)

        assert file_state(root, path).unwrap() == expected

    def test_broken_symlink_is_rejected(self, tmp_path: Path) -> None:
        (tmp_path / "link.py").symlink_to(tmp_path / "missing.py")

        assert file_state(ProjectRootPath(tmp_path), ProjectPathId("@/link.py")).is_err(InvalidProjectPath)

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO creation is unavailable.")
    def test_nonregular_entry_has_no_state(self, tmp_path: Path) -> None:
        os.mkfifo(tmp_path / "pipe.py")

        assert file_state(ProjectRootPath(tmp_path), ProjectPathId("@/pipe.py")).unwrap() is None

    def test_propagates_access_failure(self, tmp_path: Path, mocker: MockerFixture) -> None:
        original_lstat = Path.lstat

        def lstat(path: Path) -> os.stat_result:
            if path == tmp_path / "locked.py":
                raise PermissionError("permission denied")
            return original_lstat(path)

        mocker.patch.object(Path, "lstat", autospec=True, side_effect=lstat)

        assert file_state(ProjectRootPath(tmp_path), ProjectPathId("@/locked.py")).is_err(PathResolutionFailed)


class TestSelectionContext:
    @pytest.mark.parametrize(
        ("identity", "expected"), [("@/src/api.py", make_bindings(package="")), ("@/other.py", None)]
    )
    def test_match_fileset__projects_template_bindings_without_rendering(
        self, tmp_path: Path, identity: str, expected: Bindings | None
    ) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))
        path = ProjectPathId(identity)
        context = make_selection_context(tmp_path, catalog)

        assert context.match_fileset(FilesetName("subject"), path).unwrap() == expected

    def test_match_fileset__reports_nested_ambiguity_without_changing_parent_scope(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(
            subject=define(reference("source")), source=define(ambiguous_selection(), module="{module}")
        )
        path = ProjectPathId("@/src/library/storage/operations.py")
        context = make_selection_context(tmp_path, catalog)

        with error_scope("rule selection", environment=True):
            (failure,) = context.match_fileset(FilesetName("subject"), path).unwrap_err()
            (following,) = validate_known_fileset(catalog, FilesetName("absent")).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.scope == ("rule selection", "fileset `subject`", "fileset `source`", "union")
        assert following.scope == ("rule selection",)

    @pytest.mark.parametrize(
        ("identity", "expected"), [("@/src/api.py", {"target": "@/src/api.py"}), ("@/other.py", None)]
    )
    def test_resolve_fileset_properties__renders_only_members(
        self, tmp_path: Path, identity: str, expected: ResolvedProperties | None
    ) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{*module}.py"), target="@/src/./{module}.py"))
        path = ProjectPathId(identity)
        context = make_selection_context(tmp_path, catalog)

        assert context.resolve_fileset_properties(FilesetName("subject"), path).unwrap() == expected

    def test_resolve_fileset_properties__propagates_render_error(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))
        path = ProjectPathId("@/src/api.py")
        context = make_selection_context(tmp_path, catalog)

        assert context.resolve_fileset_properties(FilesetName("subject"), path).is_err(errors.RequiredPropertyBinding)

    def test_resolve_fileset_properties__propagates_matching_error(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(subject=define(ambiguous_selection(), module="{module}"))
        path = ProjectPathId("@/src/library/storage/operations.py")
        context = make_selection_context(tmp_path, catalog)

        assert context.resolve_fileset_properties(FilesetName("subject"), path).is_err(errors.AmbiguousSelection)

    def test_discover_fileset_matches__groups_relevant_bindings_without_rendering(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/api.py", "src/other.py", "src/core/api.py", "src/core/other.py", "src/excluded.py")
        catalog = make_valid_catalog(
            subject=define(
                difference(glob("@/src/{**package}/{*module}.py"), exact("@/src/excluded.py")), package="{package}"
            )
        )
        context = make_selection_context(tmp_path, catalog)
        fileset = FilesetName("subject")

        assert context.match_fileset(fileset, ProjectPathId("@/src/api.py")).unwrap() == make_bindings(package="")
        assert context.discover_fileset_matches(fileset).unwrap().partitions == (
            make_selection_partition("@/src/api.py", "@/src/other.py", package=""),
            make_selection_partition("@/src/core/api.py", "@/src/core/other.py", package="core"),
        )
        assert context.match_fileset(fileset, ProjectPathId("@/src/core/api.py")).unwrap() == make_bindings(
            package="core"
        )

    def test_discover_fileset_matches__propagates_discovery_error(self, tmp_path: Path) -> None:
        context = make_selection_context(tmp_path, make_valid_catalog(subject=define(glob("@/../*.py"))))

        assert context.discover_fileset_matches(FilesetName("subject")).is_err(InvalidProjectPath)

    def test_discover_fileset_matches__reports_nested_ambiguity_without_changing_parent_scope(
        self, tmp_path: Path
    ) -> None:
        make_files(tmp_path, "src/library/storage/operations.py")
        catalog = make_valid_catalog(
            subject=define(reference("source")), source=define(ambiguous_selection(), module="{module}")
        )
        context = make_selection_context(tmp_path, catalog)

        with error_scope("rule selection", environment=True):
            (failure,) = context.discover_fileset_matches(FilesetName("subject")).unwrap_err()
            (following,) = validate_known_fileset(catalog, FilesetName("absent")).unwrap_err()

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
        context = make_selection_context(tmp_path, catalog)
        render_spy = mocker.spy(PropertyTemplate, "render")

        (partition,) = context.discover_fileset(FilesetName("subject")).unwrap()

        assert partition.properties == {"target": "@/src/api.py"}
        assert partition.files.filenames == frozenset(
            {"@/tests/first/test_api.py", "@/tests/first/nested/test_api.py", "@/tests/second/test_api.py"}
        )
        assert render_spy.call_count == 2

    def test_discover_fileset__render_error_reports_smallest_filename_in_binding_group(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/z.py", "src/a.py")
        catalog = make_valid_catalog(subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))
        context = make_selection_context(tmp_path, catalog)

        (failure,) = context.discover_fileset(FilesetName("subject")).unwrap_err()

        assert isinstance(failure, errors.RequiredPropertyBinding)
        assert failure.scope == ("fileset `subject`", "file `@/src/a.py`", "property `package`")
