from __future__ import annotations

import os
from pathlib import Path

import pytest
from llm_tool_cli.paths import ProjectPathId, ProjectRootPath
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from pytest_mock import MockerFixture

from depmesh.filesets import Bindings, PropertyTemplate, SelectionExpression, errors
from depmesh.filesets.context import is_eligible_file, validate_known_fileset
from depmesh.filesets.entities import MISSING, FilesetName, ResolvedProperties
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
    select,
    variable,
)


class TestValidateKnownFileset:
    def test_declared_name_is_valid(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/a.py")))

        assert validate_known_fileset(catalog, FilesetName("subject")).unwrap() is None

    def test_unknown_name_is_error(self) -> None:
        assert validate_known_fileset(make_valid_catalog(), FilesetName("absent")).unwrap_err() == [
            errors.UnknownFileset(context="fileset query", fileset=FilesetName("absent"))
        ]


class TestIsEligibleFile:
    @pytest.mark.parametrize(
        ("identity", "existing", "prospective"),
        [
            ("@/a.py", True, True),
            ("@/missing.py", False, True),
            ("@/a.py/child", False, True),
            ("@/directory.py", False, False),
            ("@/", False, False),
        ],
    )
    def test_distinguishes_existing_and_prospective_file_eligibility(
        self, tmp_path: Path, identity: str, existing: bool, prospective: bool
    ) -> None:
        make_files(tmp_path, "a.py")
        (tmp_path / "directory.py").mkdir()
        root = ProjectRootPath(tmp_path)
        path = ProjectPathId(identity)

        assert is_eligible_file(root, path, allow_missing=False).unwrap() == existing
        assert is_eligible_file(root, path, allow_missing=True).unwrap() == prospective

    @pytest.mark.parametrize("allow_missing", [False, True])
    def test_symlink_is_not_eligible_under_either_policy(self, tmp_path: Path, allow_missing: bool) -> None:
        (tmp_path / "link.py").symlink_to(tmp_path / "missing.py")

        assert is_eligible_file(
            ProjectRootPath(tmp_path), ProjectPathId("@/link.py"), allow_missing=allow_missing
        ).is_err(InvalidProjectPath)


class TestSelectionContext:
    @pytest.mark.parametrize(
        ("matches", "expected"),
        [
            ((), None),
            ((None, None), None),
            ((None, Bindings(), None), Bindings()),
            (
                (None, make_bindings(M=MISSING, E=""), None, make_bindings(E="", M=MISSING)),
                make_bindings(M=MISSING, E=""),
            ),
        ],
    )
    def test_agree_matches__successful_matches_must_agree(
        self, tmp_path: Path, matches: tuple[Bindings | None, ...], expected: Bindings | None
    ) -> None:
        path = ProjectPathId("@/a.py")
        context = make_selection_context(tmp_path)

        assert context.agree_matches(path, iter(matches)).unwrap() == expected

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            (make_bindings(M="left"), make_bindings(M="right")),
            (Bindings(), make_bindings(M=MISSING)),
            (Bindings(), make_bindings(M="")),
            (make_bindings(M=MISSING), make_bindings(M="")),
            (make_bindings(M=MISSING), make_bindings(M="MISSING")),
        ],
    )
    def test_agree_matches__conflict_reports_first_conflicting_successes_in_named_scope(
        self, tmp_path: Path, first: Bindings, second: Bindings
    ) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py")))
        path = ProjectPathId("@/a.py")
        context = make_selection_context(tmp_path, catalog, scope=FilesetName("source"))

        result = context.agree_matches(path, (None, first, first, None, second))

        assert result.unwrap_err() == [
            errors.AmbiguousSelection(
                identity=path, context="fileset `source`", first=first.values, second=second.values
            )
        ]

    def test_agree_matches__conflict_describes_rule_scope(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), module="left"), second=define(exact("@/a.py"), module="right")
        )
        selection = select(None, module=variable("M"))
        path = ProjectPathId("@/a.py")
        context = make_selection_context(tmp_path, catalog, scope=selection)
        first = make_bindings(M="left")
        second = make_bindings(M="right")

        result = context.agree_matches(path, (first, second))

        assert result.unwrap_err() == [
            errors.AmbiguousSelection(
                identity=path,
                context='rule selection {"fileset": null, "properties": {"module": {"name": "M", "optional": false}}}',
                first=first.values,
                second=second.values,
            )
        ]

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

    @pytest.mark.parametrize("scope", [FilesetName("subject"), reference("subject")])
    def test_match_fileset__reports_nested_ambiguity_without_changing_parent_scope(
        self, tmp_path: Path, scope: FilesetName | SelectionExpression
    ) -> None:
        catalog = make_valid_catalog(
            subject=define(reference("source")), source=define(ambiguous_selection(), module="{module}")
        )
        path = ProjectPathId("@/src/library/storage/operations.py")
        context = make_selection_context(tmp_path, catalog, scope=scope)

        (failure,) = context.match_fileset(FilesetName("subject"), path).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.context == "fileset `source`"
        assert context.scope == scope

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

    @pytest.mark.parametrize("scope", [FilesetName("subject"), reference("subject")])
    def test_discover_fileset_matches__reports_nested_ambiguity_without_changing_parent_scope(
        self, tmp_path: Path, scope: FilesetName | SelectionExpression
    ) -> None:
        make_files(tmp_path, "src/library/storage/operations.py")
        catalog = make_valid_catalog(
            subject=define(reference("source")), source=define(ambiguous_selection(), module="{module}")
        )
        context = make_selection_context(tmp_path, catalog, scope=scope)

        (failure,) = context.discover_fileset_matches(FilesetName("subject")).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.context == "fileset `source`"
        assert context.scope == scope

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
        assert partition.filenames == frozenset(
            {"@/tests/first/test_api.py", "@/tests/first/nested/test_api.py", "@/tests/second/test_api.py"}
        )
        assert render_spy.call_count == 2

    def test_discover_fileset__render_error_reports_smallest_filename_in_binding_group(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/z.py", "src/a.py")
        catalog = make_valid_catalog(subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))
        context = make_selection_context(tmp_path, catalog)

        (failure,) = context.discover_fileset(FilesetName("subject")).unwrap_err()

        assert isinstance(failure, errors.RequiredPropertyBinding)
        assert failure.identity == "@/src/a.py"

    @pytest.mark.parametrize(
        ("identity", "expected"), [("@/a.py", True), ("@/missing.py", False), ("@/directory.py", False)]
    )
    def test_is_existing_file__requires_regular_existing_file(
        self, tmp_path: Path, identity: str, expected: bool
    ) -> None:
        make_files(tmp_path, "a.py")
        (tmp_path / "directory.py").mkdir()
        context = make_selection_context(tmp_path)

        assert context.is_existing_file(ProjectPathId(identity)).unwrap() == expected

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO creation is unavailable.")
    def test_is_existing_file__rejects_nonregular_entry(self, tmp_path: Path) -> None:
        os.mkfifo(tmp_path / "pipe.py")
        context = make_selection_context(tmp_path)

        assert not context.is_existing_file(ProjectPathId("@/pipe.py")).unwrap()

    def test_is_existing_file__propagates_access_failure(self, tmp_path: Path, mocker: MockerFixture) -> None:
        context = make_selection_context(tmp_path)
        original_lstat = Path.lstat

        def lstat(path: Path) -> os.stat_result:
            if path == tmp_path / "locked.py":
                raise PermissionError("permission denied")
            return original_lstat(path)

        mocker.patch.object(Path, "lstat", autospec=True, side_effect=lstat)

        assert context.is_existing_file(ProjectPathId("@/locked.py")).is_err(PathResolutionFailed)
