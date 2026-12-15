from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from llm_tool_cli.config.project import ProjectConfig, project_config
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Result
from llm_tool_cli.paths import ProjectConfigPath, ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath
from pytest_mock import MockerFixture

from depmesh.domain.entities import FileState
from depmesh.filesets import (
    FilesetCatalog,
    FilesetDiscovery,
    PropertyTemplate,
    SelectionExpression,
    SelectionMatches,
    SelectionPartition,
    discover_fileset,
    discover_selection,
    errors,
    is_fileset_member,
    validate_rule_selection,
)
from depmesh.filesets.context import validate_known_fileset
from depmesh.filesets.entities import MISSING, FilesetName
from depmesh.filesets.matching import match_fileset
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    difference,
    exact,
    glob,
    intersection,
    literal,
    make_bindings,
    make_files,
    make_selection_partition,
    make_valid_catalog,
    reference,
    select,
    union,
    variable,
    workspace_scope,
)

pytestmark = pytest.mark.usefixtures("project_settings")


def discover_matches(catalog: FilesetCatalog, selection: SelectionExpression) -> Result[SelectionMatches]:
    validate_rule_selection(catalog, selection).unwrap()
    with workspace_scope(catalog):
        return discover_selection(FilesetDiscovery(), selection)


class TestFilesetDiscovery:
    def test_discover_fileset_matches__groups_relevant_bindings_without_rendering(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/api.py", "src/other.py", "src/core/api.py", "src/core/other.py", "src/excluded.py")
        catalog = make_valid_catalog(
            subject=define(
                difference(glob("@/src/{**package}/{*module}.py"), exact("@/src/excluded.py")), package="{package}"
            )
        )
        fileset = FilesetName("subject")

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            assert match_fileset(fileset, ProjectPathId("@/src/api.py")).unwrap() == make_bindings(package="")
            assert discovery.discover_fileset_matches(fileset).unwrap().partitions == (
                make_selection_partition("@/src/api.py", "@/src/other.py", package=""),
                make_selection_partition("@/src/core/api.py", "@/src/core/other.py", package="core"),
            )
            assert match_fileset(fileset, ProjectPathId("@/src/core/api.py")).unwrap() == make_bindings(package="core")

    def test_discover_fileset_matches__propagates_discovery_error(self, tmp_path: Path) -> None:
        (tmp_path / "linked").symlink_to(tmp_path)

        with workspace_scope(make_valid_catalog(subject=define(glob("@/linked/*.py")))):
            discovery = FilesetDiscovery()
            assert discovery.discover_fileset_matches(FilesetName("subject")).is_err(InvalidProjectPath)

    def test_discover_fileset_matches__reports_nested_ambiguity_without_changing_parent_scope(
        self, tmp_path: Path
    ) -> None:
        make_files(tmp_path, "src/library/storage/operations.py")
        catalog = make_valid_catalog(
            subject=define(reference("source")), source=define(ambiguous_selection(), module="{module}")
        )

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            with error_scope("rule selection", environment=True):
                (failure,) = discovery.discover_fileset_matches(FilesetName("subject")).unwrap_err()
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
            discovery = FilesetDiscovery()
            (partition,) = discovery.discover_fileset(FilesetName("subject")).unwrap()

        assert partition.properties == {"target": "@/src/api.py"}
        assert partition.files.filenames == frozenset(
            {"@/tests/first/test_api.py", "@/tests/first/nested/test_api.py", "@/tests/second/test_api.py"}
        )
        assert render_spy.call_count == 2

    def test_discover_fileset__render_error_reports_smallest_filename_in_binding_group(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/z.py", "src/a.py")
        catalog = make_valid_catalog(subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            (failure,) = discovery.discover_fileset(FilesetName("subject")).unwrap_err()

        assert isinstance(failure, errors.RequiredPropertyBinding)
        assert failure.scope == ("fileset `subject`", "file `@/src/a.py`", "property `package`")


class TestDiscoverFileset:
    def test_groups_members_by_complete_resolved_properties_in_deterministic_order(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/b/one.py", "src/a/nested/two.py", "src/root.py", "src/a/one.py", "other.py")
        catalog = make_valid_catalog(
            subject=define(
                union(glob("@/src/{*module}/**/*.py"), glob("@/src/*.py"), exact("@/future.py")),
                module="{module?}",
                kind="code",
                empty="",
            )
        )

        with workspace_scope(catalog):
            partitions = discover_fileset(FilesetDiscovery(), FilesetName("subject")).unwrap()

        assert all(partition.fileset == "subject" for partition in partitions)
        assert [(partition.properties, dict(partition.files)) for partition in partitions] == [
            ({"kind": "code"}, {"@/src/root.py": FileState.present, "@/future.py": FileState.missing}),
            (
                {"kind": "code", "module": "a"},
                {"@/src/a/one.py": FileState.present, "@/src/a/nested/two.py": FileState.present},
            ),
            ({"kind": "code", "module": "b"}, {"@/src/b/one.py": FileState.present}),
        ]

    def test_empty_property_map_still_groups_members(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/first.py", "src/second.py")
        catalog = make_valid_catalog(subject=define(union(glob("@/src/*"), exact("@/missing.py"))))

        with workspace_scope(catalog):
            (partition,) = discover_fileset(FilesetDiscovery(), FilesetName("subject")).unwrap()

        assert partition.fileset == "subject"
        assert partition.properties == {}
        assert partition.files.filenames == frozenset({"@/missing.py", "@/src/first.py", "@/src/second.py"})

    def test_explicit_member_can_form_a_partition_before_it_exists(self) -> None:
        catalog = make_valid_catalog(subject=define(union(exact("@/future.py"), glob("@/src/*.py"))))
        fileset = FilesetName("subject")

        with workspace_scope(catalog):
            assert is_fileset_member(fileset, ProjectPathId("@/future.py")).unwrap()
            (partition,) = discover_fileset(FilesetDiscovery(), fileset).unwrap()
        assert dict(partition.files) == {"@/future.py": FileState.missing}

    def test_normalizes_path_properties_before_partitioning(self, tmp_path: Path) -> None:
        make_files(tmp_path, "tests/first/test_api.py", "tests/second/test_api.py")
        catalog = make_valid_catalog(
            subject=define(glob("@/tests/{*case}/test_{*module}.py"), target="@/src/{case}/../{module}.py")
        )

        with workspace_scope(catalog):
            (partition,) = discover_fileset(FilesetDiscovery(), FilesetName("subject")).unwrap()

        assert partition.properties == {"target": "@/src/api.py"}
        assert partition.files.filenames == frozenset({"@/tests/first/test_api.py", "@/tests/second/test_api.py"})

    def test_applies_nested_membership_and_property_constraints(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/keep.py", "src/other.py", "src/skip.py")
        catalog = make_valid_catalog(
            source=define(glob("@/src/{*module}.py"), module="{module}"),
            subject=define(
                intersection(
                    difference(reference("source"), exact("@/src/skip.py")), select("source", module=literal("keep"))
                ),
                kind="selected",
            ),
        )

        with workspace_scope(catalog):
            (partition,) = discover_fileset(FilesetDiscovery(), FilesetName("subject")).unwrap()

        assert partition.properties == {"kind": "selected"}
        assert partition.files.filenames == frozenset({"@/src/keep.py"})

    def test_unknown_fileset_is_rejected_before_accessing_root(self, tmp_path: Path) -> None:
        root = tmp_path / "loop"
        root.symlink_to(root)

        with workspace_scope():
            with project_config.scope(ProjectConfig(config_path=ProjectConfigPath(root / "depmesh.toml"))):
                assert discover_fileset(FilesetDiscovery(), FilesetName("absent")).unwrap_err() == [
                    errors.UnknownFileset(scope=("fileset query",), fileset=FilesetName("absent"))
                ]

    def test_propagates_selection_discovery_error(self, tmp_path: Path) -> None:
        (tmp_path / "linked").symlink_to(tmp_path)
        catalog = make_valid_catalog(subject=define(glob("@/linked/*.py")))

        with workspace_scope(catalog):
            assert discover_fileset(FilesetDiscovery(), FilesetName("subject")).is_err(InvalidProjectPath)

    def test_reports_required_template_error_for_discovered_member(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/api.py")
        catalog = make_valid_catalog(subject=define(glob("@/src/{**package}/{*module}"), package="{package}"))

        with workspace_scope(catalog):
            (failure,) = discover_fileset(FilesetDiscovery(), FilesetName("subject")).unwrap_err()

        assert isinstance(failure, errors.RequiredPropertyBinding)
        assert failure.scope == ("fileset query", "fileset `subject`", "file `@/src/api.py`", "property `package`")
        assert failure.binding == "package"

    def test_propagates_ambiguity_of_existing_member(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/library/storage/operations.py")
        catalog = make_valid_catalog(subject=define(ambiguous_selection(), module="{module}"))

        with workspace_scope(catalog):
            (failure,) = discover_fileset(FilesetDiscovery(), FilesetName("subject")).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.identity == "@/src/library/storage/operations.py"
        assert failure.scope == ("fileset query", "fileset `subject`", "union")

    def test_subsequent_queries_observe_filesystem_changes(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/*.py")))
        fileset = FilesetName("subject")
        with workspace_scope(catalog):
            assert discover_fileset(FilesetDiscovery(), fileset).unwrap() == ()

            make_files(tmp_path, "src/first.py")
            (partition,) = discover_fileset(FilesetDiscovery(), fileset).unwrap()
            assert partition.files.filenames == frozenset({"@/src/first.py"})

            (tmp_path / "src/first.py").rename(tmp_path / "src/renamed.py")
            (partition,) = discover_fileset(FilesetDiscovery(), fileset).unwrap()
            assert partition.files.filenames == frozenset({"@/src/renamed.py"})

            (tmp_path / "src/renamed.py").unlink()
            assert discover_fileset(FilesetDiscovery(), fileset).unwrap() == ()


class TestDiscoverSelection:
    def test_empty_selection_returns_no_matches(self, tmp_path: Path) -> None:
        make_files(tmp_path, "unclassified.py")

        assert discover_matches(make_valid_catalog(), union()).unwrap() == SelectionMatches()

    def test_returns_all_named_bindings_in_sorted_identity_order(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/z.py", "src/a/child.py", "src/a.py", "other.py")
        catalog = make_valid_catalog(
            source=define(union(glob("@/src/{*module}/**/*.py"), glob("@/src/*.py")), module="{module?}")
        )
        selection = select("source", module=variable("M", optional=True), identity=variable("P"))

        matches = discover_matches(catalog, selection).unwrap()

        assert matches.partitions == (
            make_selection_partition("@/src/a.py", M=MISSING, P="@/src/a.py"),
            make_selection_partition("@/src/a/child.py", M="a", P="@/src/a/child.py"),
            make_selection_partition("@/src/z.py", M=MISSING, P="@/src/z.py"),
        )

    def test_union_deduplicates_existing_matches_and_keeps_explicit_missing_paths(self, tmp_path: Path) -> None:
        make_files(tmp_path, "a.py", "b.py", "other.txt")
        catalog = make_valid_catalog(
            first=define(glob("@/*.py")), second=define(union(exact("@/a.py"), exact("@/future.py")))
        )

        assert discover_matches(catalog, union(reference("first"), reference("second"))).unwrap().partitions == (
            make_selection_partition("@/a.py", "@/b.py", missing_filenames=("@/future.py",)),
        )

    @pytest.mark.parametrize(
        ("selection", "expected"),
        [
            (
                intersection(select("first", module=variable("M")), select("second", module=variable("M"))),
                (make_selection_partition("@/src/a/a.py", M="a"),),
            ),
            (
                difference(select("first", module=variable("M")), select("second", module=variable("M"))),
                (make_selection_partition("@/src/a/b.py", M="a"), make_selection_partition("@/src/b/c.py", M="b")),
            ),
        ],
    )
    def test_set_operations_filter_by_full_membership_and_binding_compatibility(
        self, tmp_path: Path, selection: SelectionExpression, expected: tuple[SelectionPartition, ...]
    ) -> None:
        make_files(tmp_path, "src/a/a.py", "src/a/b.py", "src/b/c.py", "other.py")
        catalog = make_valid_catalog(
            first=define(glob("@/src/{*module}/*.py"), module="{module}"),
            second=define(glob("@/src/a/{*module}.py"), module="{module}"),
        )

        assert discover_matches(catalog, selection).unwrap().partitions == expected

    def test_catalog_wide_selector_does_not_combine_different_property_maps(self, tmp_path: Path) -> None:
        make_files(tmp_path, "a.py", "b.py", "unrelated.py")
        catalog = make_valid_catalog(
            kind=define(union(reference("module"), reference("complete")), kind="code"),
            module=define(exact("@/a.py"), module="library"),
            complete=define(exact("@/b.py"), kind="code", module="storage"),
        )
        selection = select(None, kind=literal("code"), module=variable("M"))

        assert discover_matches(catalog, selection).unwrap().partitions == (
            make_selection_partition("@/b.py", M="storage"),
        )

    def test_scoped_selection_does_not_inventory_unselected_filesets_or_directories(
        self, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        make_files(tmp_path, "selected/a.py", "unrelated/b.py")
        (tmp_path / "linked").symlink_to(tmp_path)
        catalog = make_valid_catalog(
            source=define(glob("@/selected/*.py")),
            unused=define(glob("@/unrelated/**/*.py")),
            invalid=define(glob("@/linked/*.py")),
        )
        original_iterdir = Path.iterdir

        def iterdir(path: Path) -> Iterator[Path]:
            if path == tmp_path / "unrelated":
                raise PermissionError("unrelated directory must not be enumerated")
            return original_iterdir(path)

        mocker.patch.object(Path, "iterdir", autospec=True, side_effect=iterdir)

        assert discover_matches(catalog, reference("source")).unwrap().partitions == (
            make_selection_partition("@/selected/a.py"),
        )

    def test_bare_reference_skips_own_template_rendering(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/api.py")
        catalog = make_valid_catalog(source=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))

        assert discover_matches(catalog, reference("source")).unwrap().partitions == (
            make_selection_partition("@/src/api.py"),
        )

    def test_property_selector_propagates_required_template_failure(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/api.py")
        catalog = make_valid_catalog(source=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))
        selection = select("source", package=literal("core"))

        assert discover_matches(catalog, selection).is_err(errors.RequiredPropertyBinding)

    def test_bare_reference_propagates_relevant_ambiguity(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/library/storage/operations.py")
        catalog = make_valid_catalog(source=define(ambiguous_selection(), module="{module}"))

        (failure,) = discover_matches(catalog, reference("source")).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.scope == ("rule selection", "fileset `source`", "union")

    def test_rule_ambiguity_reports_a_conflicting_identity(self, tmp_path: Path) -> None:
        make_files(tmp_path, "z.py", "a.py")
        catalog = make_valid_catalog(
            first=define(glob("@/*"), module="library"), second=define(reference("first"), module="storage")
        )
        selection = select(None, module=variable("M"))

        (failure,) = discover_matches(catalog, selection).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.identity in {"@/a.py", "@/z.py"}
        assert failure.scope == ("rule selection", "property selection")

    @pytest.mark.parametrize(
        "selection",
        [intersection(reference("first"), reference("invalid")), difference(reference("first"), reference("invalid"))],
    )
    @pytest.mark.parametrize("first_exists", [False, True])
    def test_discovers_all_selected_operands_even_if_first_has_no_members(
        self, tmp_path: Path, selection: SelectionExpression, first_exists: bool
    ) -> None:
        if first_exists:
            make_files(tmp_path, "a.py")
        (tmp_path / "linked").symlink_to(tmp_path)
        catalog = make_valid_catalog(first=define(glob("@/a.py")), invalid=define(glob("@/linked/*.py")))

        expected = (make_selection_partition("@/a.py"),) if first_exists else ()
        assert discover_matches(catalog, reference("first")).unwrap().partitions == expected

        (failure,) = discover_matches(catalog, selection).unwrap_err()
        assert isinstance(failure, InvalidProjectPath)
        assert "fileset `invalid`" in failure.scope

    def test_subsequent_queries_observe_filesystem_changes(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(source=define(glob("@/src/*.py")))
        selection = reference("source")
        assert discover_matches(catalog, selection).unwrap() == SelectionMatches()

        make_files(tmp_path, "src/first.py")
        assert discover_matches(catalog, selection).unwrap().partitions == (
            make_selection_partition("@/src/first.py"),
        )

        (tmp_path / "src/first.py").rename(tmp_path / "src/renamed.py")
        assert discover_matches(catalog, selection).unwrap().partitions == (
            make_selection_partition("@/src/renamed.py"),
        )

        (tmp_path / "src/renamed.py").unlink()
        assert discover_matches(catalog, selection).unwrap() == SelectionMatches()
