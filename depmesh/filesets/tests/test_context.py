from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

import pytest
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Result
from llm_tool_cli.paths import ProjectGlobPattern, ProjectPathId, ResolvedProjectPath
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from pytest_mock import MockerFixture

from depmesh.domain.entities import FileState
from depmesh.filesets import (
    Bindings,
    CommandSelection,
    FilesetCache,
    FilesetCatalog,
    PropertyTemplate,
    Selection,
    SelectionExpression,
    SelectionMatches,
    SelectionPartition,
    discover_selection,
    errors,
    file_state,
    fileset_cache,
    read_file_digests,
    validate_rule_selection,
)
from depmesh.filesets.context import _resolved_file_state
from depmesh.filesets.entities import MISSING, BindingName, FilesetName, ResolvedProperties
from depmesh.filesets.errors import FileReadFailed
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    difference,
    exact,
    glob,
    intersection,
    literal,
    make_bindings,
    make_catalog_with_competing_failures,
    make_files,
    make_selection_partition,
    make_valid_catalog,
    reference,
    select,
    union,
    variable,
    workspace_scope,
)


def match(catalog: FilesetCatalog, selection: SelectionExpression, path: str) -> Result[Bindings | None]:
    validate_rule_selection(catalog, selection).unwrap()
    with workspace_scope(catalog) as cache:
        return cache.match_selection(selection, ProjectPathId(path))


def discover_matches(catalog: FilesetCatalog, selection: SelectionExpression) -> Result[SelectionMatches]:
    validate_rule_selection(catalog, selection).unwrap()
    with workspace_scope(catalog):
        return discover_selection(selection)


@pytest.mark.usefixtures("project_settings")
class TestFilesetCache:
    def test_register_glob__preserves_first_classification(self, tmp_path: Path) -> None:
        missing, directory = ProjectPathId("@/missing"), ProjectPathId("@/directory")
        observed = ProjectPathId("@/observed")
        (tmp_path / "directory").mkdir()
        cache = FilesetCache()
        cache.ensure_file_states({missing, directory}).unwrap()

        (tmp_path / "directory").rmdir()
        make_files(tmp_path, "missing", "directory", "observed")
        pattern = ProjectGlobPattern.parse("@/*").unwrap()
        assert cache.register_glob(pattern, iter((missing, directory, observed))) == frozenset({observed})
        (tmp_path / "observed").unlink()

        assert cache.file_state(missing).unwrap() == FileState.missing
        assert cache.file_state(directory).unwrap() is None
        assert cache.file_state(observed).unwrap() == FileState.present

    def test_paths_for_direct_lookup__keeps_unknown_and_missing_paths_without_inspecting_them(
        self, tmp_path: Path
    ) -> None:
        present, missing = ProjectPathId("@/present"), ProjectPathId("@/missing")
        directory, unknown = ProjectPathId("@/directory.py"), ProjectPathId("@/unknown")
        (tmp_path / "present").touch()
        (tmp_path / "directory.py").mkdir()
        cache = FilesetCache()
        cache.ensure_file_states({present, missing, directory}).unwrap()
        cache.register_glob(ProjectGlobPattern.parse("@/*.py").unwrap(), [])

        assert cache.paths_for_direct_lookup({present, missing, directory, unknown}) == frozenset({missing, unknown})
        assert cache.paths_for_direct_lookup(set()) == frozenset()
        (tmp_path / "unknown").touch()
        assert cache.file_state(unknown).unwrap() == FileState.present

    def test_paths_for_direct_lookup__a_match_in_one_glob_cannot_hide_an_omission_in_another(self) -> None:
        retained, deleted = ProjectPathId("@/kept.py"), ProjectPathId("@/deleted.py")
        unrelated = ProjectPathId("@/notes.md")
        paths = frozenset({retained, deleted, unrelated})
        cache = FilesetCache()
        cache.register_glob(ProjectGlobPattern.parse("@/*").unwrap(), paths)
        cache.register_glob(ProjectGlobPattern.parse("@/*.py").unwrap(), [retained])

        assert cache.paths_for_direct_lookup(paths) == frozenset({deleted})

    def test_paths_for_direct_lookup__checks_a_later_observation_against_an_earlier_empty_glob(
        self, tmp_path: Path
    ) -> None:
        cache = FilesetCache()
        cache.register_glob(ProjectGlobPattern.parse("@/*.py").unwrap(), [])
        path = ProjectPathId("@/new.py")
        (tmp_path / "new.py").touch()
        assert cache.file_state(path).unwrap() == FileState.present

        assert cache.paths_for_direct_lookup({path}) == frozenset({path})

    def test_ensure_file_states__classifies_only_unknown_paths(self, tmp_path: Path) -> None:
        first, second = ProjectPathId("@/first"), ProjectPathId("@/second")
        cache = FilesetCache()
        cache.ensure_file_states({first}).unwrap()
        make_files(tmp_path, "first", "second")

        cache.ensure_file_states({first, second}).unwrap()
        (tmp_path / "second").unlink()

        assert cache.file_state(first).unwrap() == FileState.missing
        assert cache.file_state(second).unwrap() == FileState.present

    def test_paths_to_recheck__restricts_results_to_requested_paths(self, tmp_path: Path) -> None:
        first, second = ProjectPathId("@/first"), ProjectPathId("@/second")
        present, directory = ProjectPathId("@/present"), ProjectPathId("@/directory")
        make_files(tmp_path, "present")
        (tmp_path / "directory").mkdir()
        cache = FilesetCache()
        cache.ensure_file_states({first, second, present, directory}).unwrap()

        assert cache.paths_to_recheck({first, present, directory}) == frozenset({first})
        assert cache.paths_to_recheck(set()) == frozenset()

    def test_register_cycle__adds_only_descendants_to_paths_to_recheck(self) -> None:
        alias = ProjectPathId("@/alias/src/file.py")
        sibling = ProjectPathId("@/aliases/src/file.py")
        missing = ProjectPathId("@/missing.py")
        cache = FilesetCache()
        cache.register_glob(ProjectGlobPattern.parse("@/**/*.py").unwrap(), [alias, sibling])
        cache.ensure_file_states({missing}).unwrap()

        assert cache.paths_to_recheck({alias, sibling, missing}) == {missing}
        cache.register_cycle(ProjectPathId("@/alias"))
        assert cache.paths_to_recheck({alias, sibling, missing}) == {alias, missing}
        assert cache.paths_to_recheck({sibling}) == set()
        assert cache.file_state(alias).unwrap() == FileState.present

    def test_eligible_paths__keeps_files_and_missing_paths(self, tmp_path: Path) -> None:
        missing, present, directory = (
            ProjectPathId("@/missing"),
            ProjectPathId("@/present"),
            ProjectPathId("@/directory"),
        )
        make_files(tmp_path, "present")
        (tmp_path / "directory").mkdir()
        cache = FilesetCache()

        assert cache.eligible_paths({missing, present, directory}).unwrap() == frozenset({missing, present})
        assert cache.eligible_paths(set()).unwrap() == frozenset()

    def test_ensure_file_states__propagates_failed_inspection(self, tmp_path: Path) -> None:
        (tmp_path / "loop").symlink_to("loop")

        assert FilesetCache().ensure_file_states({ProjectPathId("@/loop")}).is_err(PathResolutionFailed)

    @pytest.mark.parametrize("match_first", [False, True], ids=["discovery", "matching"])
    def test_match_fileset__shares_nested_source_failure_with_discovery(
        self, tmp_path: Path, match_first: bool
    ) -> None:
        script = tmp_path / "changed.py"
        script.write_text("raise SystemExit(7)")
        catalog = make_valid_catalog(
            changes=define(CommandSelection(command=(sys.executable, script.name))),
            alias=define(reference("changes")),
        )
        changes = FilesetName("changes")
        alias = FilesetName("alias")
        fixed = ProjectPathId("@/fixed")

        with workspace_scope(catalog) as cache:
            if match_first:
                failure = cache.match_fileset(alias, fixed).unwrap_err()
            else:
                failure = cache.discover_fileset_matches(alias).unwrap_err()
            script.write_text("print('fixed')")
            assert cache.match_fileset(changes, fixed).unwrap_err() == failure
            assert cache.enumerate_fileset(changes).unwrap_err() == failure
            assert cache.discover_fileset_matches(changes).unwrap_err() == failure

        with workspace_scope(catalog) as cache:
            assert cache.match_fileset(changes, fixed).unwrap() == Bindings({})

        assert failure == [
            errors.FilesetCommandFailed(scope=("fileset `alias`", "fileset `changes`"), returncode=7, stderr="")
        ]

    def test_file_state__caches_each_successful_classification_only_for_this_cache(self, tmp_path: Path) -> None:
        paths = [ProjectPathId("@/file"), ProjectPathId("@/future"), ProjectPathId("@/directory")]
        (tmp_path / "file").touch()
        (tmp_path / "directory").mkdir()
        cache = FilesetCache()
        original = [FileState.present, FileState.missing, None]
        assert [cache.file_state(path).unwrap() for path in paths] == original

        (tmp_path / "file").rename(tmp_path / "future")
        (tmp_path / "directory").rmdir()

        assert [cache.file_state(path).unwrap() for path in paths] == original
        fresh = FilesetCache()
        assert [fresh.file_state(path).unwrap() for path in paths] == [
            FileState.missing,
            FileState.present,
            FileState.missing,
        ]

    def test_file_state__retries_failed_inspection(self, tmp_path: Path) -> None:
        cache = FilesetCache()
        path = ProjectPathId("@/link")
        (tmp_path / "link").symlink_to("link")
        assert cache.file_state(path).is_err(PathResolutionFailed)

        (tmp_path / "link").unlink()
        assert cache.file_state(path).unwrap() == FileState.missing

    def test_match_fileset__evaluates_each_definition_once_per_identity(self, mocker: MockerFixture) -> None:
        definitions = {"f0": define(exact("@/a")), "f1": define(exact("@/b"))}
        for index in range(2, 19):
            definitions[f"f{index}"] = define(union(reference(f"f{index - 2}"), reference(f"f{index - 1}")))
        catalog = make_valid_catalog(**definitions)
        evaluate = mocker.spy(Selection, "match_fileset_steps")
        subject = FilesetName("f18")

        with workspace_scope(catalog) as cache:
            assert cache.match_fileset(subject, ProjectPathId("@/a")).unwrap() == Bindings({})
            assert cache.match_fileset(subject, ProjectPathId("@/other")).unwrap() is None

        evaluations = [(id(call.args[0]), call.args[1]) for call in evaluate.call_args_list]
        assert len(evaluations) == len(set(evaluations)) == 2 * len(definitions)

    def test_match_fileset__reads_workspace(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/a.py")))

        with workspace_scope(catalog) as cache:
            assert cache.match_fileset(FilesetName("subject"), ProjectPathId("@/a.py")).unwrap() == Bindings({})

    @pytest.mark.parametrize(
        ("identity", "expected"), [("@/src/api.py", make_bindings(package="")), ("@/other.py", None)]
    )
    def test_match_fileset__projects_template_bindings_without_rendering(
        self, identity: str, expected: Bindings | None
    ) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))
        path = ProjectPathId(identity)

        with workspace_scope(catalog) as cache:
            assert cache.match_fileset(FilesetName("subject"), path).unwrap() == expected

    def test_match_fileset__reports_nested_ambiguity_without_changing_parent_scope(self) -> None:
        catalog = make_valid_catalog(
            subject=define(reference("source")), source=define(ambiguous_selection(), module="{module}")
        )
        path = ProjectPathId("@/src/library/storage/operations.py")

        with workspace_scope(catalog) as cache:
            for parent in ("first", "retry"):
                with error_scope(parent, environment=True):
                    (failure,) = cache.match_fileset(FilesetName("subject"), path).unwrap_err()
                    following = errors.UnknownFileset(fileset=FilesetName("absent"))

                assert isinstance(failure, errors.AmbiguousSelection)
                assert failure.scope == (parent, "fileset `subject`", "fileset `source`", "union")
                assert following.scope == (parent,)

    def test_match_fileset__reports_property_failure_before_later_ambiguity(self) -> None:
        with workspace_scope(make_catalog_with_competing_failures()) as cache:
            (failure,) = cache.match_fileset(FilesetName("subject"), ProjectPathId("@/src/api.py")).unwrap_err()

        assert isinstance(failure, errors.RequiredPropertyBinding)
        assert failure.scope == (
            "fileset `subject`",
            "union",
            "property selection",
            "fileset `source`",
            "file `@/src/api.py`",
            "property `package`",
        )

    @pytest.mark.parametrize(
        ("identity", "expected"), [("@/src/api.py", {"target": "@/src/api.py"}), ("@/other.py", None)]
    )
    def test_resolve_member_properties__renders_only_members(
        self, identity: str, expected: ResolvedProperties | None
    ) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{*module}.py"), target="@/src/./{module}.py"))
        path = ProjectPathId(identity)

        with workspace_scope(catalog) as cache:
            assert cache.resolve_member_properties(FilesetName("subject"), path).unwrap() == expected

    def test_resolve_member_properties__propagates_matching_error(self) -> None:
        catalog = make_valid_catalog(subject=define(ambiguous_selection(), module="{module}"))
        path = ProjectPathId("@/src/library/storage/operations.py")

        with workspace_scope(catalog) as cache:
            (failure,) = cache.resolve_member_properties(FilesetName("subject"), path).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.scope == ("fileset `subject`", "union")

    def test_resolve_member_properties__member_with_no_properties_returns_empty_map(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/README.md")))

        with workspace_scope(catalog) as cache:
            properties = cache.resolve_member_properties(FilesetName("subject"), ProjectPathId("@/README.md")).unwrap()
        assert properties == {}

    @pytest.mark.parametrize(
        ("path", "subject"),
        [
            ("@/src/tests/test_api.py", "@/src/api.py"),
            ("@/src/core/nested/tests/test_api.py", "@/src/core/nested/api.py"),
        ],
    )
    def test_resolve_member_properties__normalizes_path_property_after_substitution(
        self, path: str, subject: str
    ) -> None:
        catalog = make_valid_catalog(
            subject=define(
                glob("@/src/{**package}/tests/test_{*module}.py"),
                named_for="@/src/{package?}/{module}.py",
            )
        )

        with workspace_scope(catalog) as cache:
            properties = cache.resolve_member_properties(FilesetName("subject"), ProjectPathId(path)).unwrap()
        assert properties == {"named_for": subject}

    def test_resolve_member_properties__empty_capture_is_substituted_and_empty_rendered_values_omitted(self) -> None:
        catalog = make_valid_catalog(
            subject=define(
                glob("src/{**package}/{*module}.py"),
                module="{module}",
                empty="{package?}",
                text="before{package?}after",
                constant="",
                whitespace="  literal  ",
            )
        )

        with workspace_scope(catalog) as cache:
            properties = cache.resolve_member_properties(
                FilesetName("subject"), ProjectPathId("@/src/api.py")
            ).unwrap()
        assert properties == {
            "module": "api",
            "text": "beforeafter",
            "whitespace": "  literal  ",
        }

    @pytest.mark.parametrize(
        ("path", "expected"),
        [("@/src/api.py", {"module": "ffun.api"}), ("@/README.md", {})],
    )
    def test_resolve_member_properties__optional_template_omits_unbound_name(
        self, path: str, expected: dict[str, str]
    ) -> None:
        catalog = make_valid_catalog(
            subject=define(
                union(glob("@/src/{*module}.py"), exact("@/README.md")),
                module="ffun.{module?}",
            )
        )

        with workspace_scope(catalog) as cache:
            properties = cache.resolve_member_properties(FilesetName("subject"), ProjectPathId(path)).unwrap()
        assert properties == expected

    def test_resolve_member_properties__optional_template_omits_missing_binding(self) -> None:
        catalog = make_valid_catalog(
            base=define(exact("@/a.py"), module="", kind="code"),
            subject=define(select("base", module=variable("M", optional=True)), module="ffun.{M?}"),
        )

        with workspace_scope(catalog) as cache:
            properties = cache.resolve_member_properties(FilesetName("subject"), ProjectPathId("@/a.py")).unwrap()
        assert properties == {}

    def test_resolve_member_properties__required_template_fails_on_empty_capture(self) -> None:
        catalog = make_valid_catalog(
            subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"),
        )

        with workspace_scope(catalog) as cache:
            result = cache.resolve_member_properties(FilesetName("subject"), ProjectPathId("@/src/api.py"))

        assert result.unwrap_err() == [
            errors.RequiredPropertyBinding(
                scope=("fileset `subject`", "file `@/src/api.py`", "property `package`"),
                binding=BindingName("package"),
                template="{package}",
            )
        ]

    def test_resolve_member_properties__required_template_fails_on_missing_property_binding(self) -> None:
        catalog = make_valid_catalog(
            source=define(exact("@/a.py"), module=""),
            subject=define(select("source", module=variable("M", optional=True)), module="{M}"),
        )

        with workspace_scope(catalog) as cache:
            result = cache.resolve_member_properties(FilesetName("subject"), ProjectPathId("@/a.py"))
        assert result.is_err(errors.RequiredPropertyBinding)

    def test_resolve_member_properties__optional_omission_does_not_hide_required_failure(self) -> None:
        catalog = make_valid_catalog(
            metadata=define(exact("@/src/api.py"), tag=""),
            subject=define(
                intersection(
                    glob("@/src/{**package}/{*module}.py"),
                    select("metadata", tag=variable("tag", optional=True)),
                ),
                text="{tag?}{package}",
            ),
        )

        with workspace_scope(catalog) as cache:
            result = cache.resolve_member_properties(FilesetName("subject"), ProjectPathId("@/src/api.py"))
        assert result.is_err(errors.RequiredPropertyBinding)

    def test_resolve_member_properties__substitution_preserves_literal_capture_text(self) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{*module}.py"), module="before{module}after"))
        path = ProjectPathId("@/src/{other?}$M[*].py")

        with workspace_scope(catalog) as cache:
            properties = cache.resolve_member_properties(FilesetName("subject"), path).unwrap()
        assert properties == {"module": "before{other?}$M[*]after"}

    def test_resolve_member_properties__invalid_rendered_path_is_an_error(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/a.py"), path="@/../outside.py"))

        with workspace_scope(catalog) as cache:
            result = cache.resolve_member_properties(FilesetName("subject"), ProjectPathId("@/a.py"))
        assert result.is_err(InvalidProjectPath)

    def test_resolve_member_properties__normalizes_path_without_following_symlinks(self, tmp_path: Path) -> None:
        (tmp_path / "link.py").symlink_to("link.py")
        catalog = make_valid_catalog(subject=define(exact("@/a.py"), path="@/./link.py"))

        with workspace_scope(catalog) as cache:
            result = cache.resolve_member_properties(FilesetName("subject"), ProjectPathId("@/a.py"))
        assert result.unwrap() == {"path": "@/link.py"}

    def test_resolve_member_properties__bare_reference_skips_inherited_properties(self) -> None:
        catalog = make_valid_catalog(
            source=define(glob("@/src/{**package}/{*module}.py"), package="{package}", kind="code"),
            subject=define(reference("source"), kind="alias"),
        )

        with workspace_scope(catalog) as cache:
            properties = cache.resolve_member_properties(
                FilesetName("subject"), ProjectPathId("@/src/api.py")
            ).unwrap()
        assert properties == {"kind": "alias"}

    @pytest.mark.parametrize(
        ("path", "expected"),
        [("@/src/minus-minus.py", None), ("@/src/minus-plus.py", {"module": "minus"})],
    )
    def test_resolve_member_properties__difference_excludes_compatible_assignments(
        self, path: str, expected: dict[str, str] | None
    ) -> None:
        catalog = make_valid_catalog(
            subject=define(
                difference(glob("@/src/{*M}-*.py"), glob("@/src/*-{*M}.py")),
                module="{M}",
            )
        )

        with workspace_scope(catalog) as cache:
            properties = cache.resolve_member_properties(FilesetName("subject"), ProjectPathId(path)).unwrap()
        assert properties == expected

    def test_resolve_member_properties__selector_matches_canonical_path_property(self) -> None:
        catalog = make_valid_catalog(
            source=define(glob("@/src/{*module}.py"), target="@/src/./{module}.py"),
            subject=define(select("source", target=literal("@/src/api.py")), kind="selected"),
        )

        with workspace_scope(catalog) as cache:
            properties = cache.resolve_member_properties(
                FilesetName("subject"), ProjectPathId("@/src/api.py")
            ).unwrap()
        assert properties == {"kind": "selected"}

    def test_match_selection__shares_definition_bindings_before_projection(self, mocker: MockerFixture) -> None:
        catalog = make_valid_catalog(source=define(glob("@/src/{*module}.py"), module="{module}"))
        path = ProjectPathId("@/src/api.py")
        scoped = select("source", module=variable("M"))
        catalog_wide = select(None, module=variable("N"))
        evaluate = mocker.spy(Selection, "match_fileset_steps")

        with workspace_scope(catalog) as cache:
            assert cache.match_selection(reference("source"), path).unwrap() == Bindings({})
            assert cache.match_selection(scoped, path).unwrap() == make_bindings(M="api")
            assert cache.match_selection(catalog_wide, path).unwrap() == make_bindings(N="api")

        assert evaluate.call_count == 1

    def test_match_selection__exact_member_matches_across_file_changes(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(source=define(exact("@/src/a.py")))
        selection = reference("source")
        assert match(catalog, selection, "@/src/a.py").unwrap() is not None

        make_files(tmp_path, "src/a.py")
        assert match(catalog, selection, "@/src/a.py").unwrap() is not None

        (tmp_path / "src/a.py").unlink()
        assert match(catalog, selection, "@/src/a.py").unwrap() is not None

    def test_match_selection__empty_union_has_no_members(self) -> None:
        catalog = make_valid_catalog(source=define(union()))

        assert match(catalog, reference("source"), "@/a.py").unwrap() is None

    def test_match_selection__bare_fileset_reference_supplies_no_bindings_and_skips_templates(self) -> None:
        catalog = make_valid_catalog(
            source=define(glob("@/src/{**package}/{*module}.py"), package="{package}", kind="code"),
        )

        assert match(catalog, reference("source"), "@/src/api.py").unwrap() == Bindings({})

    def test_match_selection__nonmember_returns_none(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py")))

        assert match(catalog, reference("source"), "@/b.py").unwrap() is None

    @pytest.mark.parametrize("optional", [False, True])
    def test_match_selection__identity_binding_is_canonical_and_always_present(self, optional: bool) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py")))
        selection = select("source", identity=variable("P", optional=optional))

        assert match(catalog, selection, "@/a.py").unwrap() == make_bindings(P="@/a.py")

    def test_match_selection__explicit_intersection_can_combine_bindings_from_separate_maps(self) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), kind="code"),
            second=define(reference("first"), module="library"),
        )
        selection = intersection(
            select("first", kind=variable("K")),
            select("second", module=variable("M")),
        )

        assert match(catalog, selection, "@/a.py").unwrap() == make_bindings(K="code", M="library")

    def test_match_selection__catalog_wide_selector_conflicting_bindings_are_ambiguous(self) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), module="library"),
            second=define(reference("first"), module="storage"),
        )
        selection = select(None, module=variable("M"))

        (failure,) = match(catalog, selection, "@/a.py").unwrap_err()
        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.identity == "@/a.py"
        assert failure.scope == ("rule selection", "property selection")
        assert {failure.first[BindingName("M")], failure.second[BindingName("M")]} == {"library", "storage"}

    def test_match_selection__explicit_rule_union_rejects_conflicting_shared_variable(self) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), module="library"),
            second=define(reference("first"), module="storage"),
        )
        selection = union(select("first", module=variable("M")), select("second", module=variable("M")))

        assert match(catalog, selection, "@/a.py").is_err(errors.AmbiguousSelection)

    def test_match_selection__existing_directory_does_not_match_rule_selection(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").mkdir()
        catalog = make_valid_catalog(source=define(exact("@/a.py"), module="a"))

        assert match(catalog, select("source", module=variable("M")), "@/a.py").unwrap() is None

    def test_discover_fileset_matches__loads_a_shared_definition_once_per_requested_name(self, tmp_path: Path) -> None:
        script = "with open('runs', 'a') as log:\n    log.write('x')\n    print(log.tell())"
        shared = define(CommandSelection(command=(sys.executable, "-c", script)))
        catalog = make_valid_catalog(
            first=shared,
            second=shared,
            alias=define(reference("first")),
            combined=define(union(reference("first"), reference("second"))),
        )
        first, second = FilesetName("first"), FilesetName("second")
        runs = tmp_path / "runs"

        with workspace_scope(catalog) as cache:
            assert not runs.exists()
            assert cache.match_fileset(FilesetName("alias"), ProjectPathId("@/1")).unwrap() == Bindings({})
            assert runs.read_text() == "x"
            assert cache.discover_fileset_matches(FilesetName("combined")).unwrap().partitions == (
                make_selection_partition("@/1", "@/2"),
            )
            assert cache.match_fileset(first, ProjectPathId("@/2")).unwrap() is None
            assert cache.match_fileset(second, ProjectPathId("@/1")).unwrap() is None
            assert cache.match_fileset(second, ProjectPathId("@/2")).unwrap() == Bindings({})

        assert runs.read_text() == "xx"

    def test_discover_fileset_matches__keeps_eligible_source_paths_without_bindings(self, tmp_path: Path) -> None:
        (tmp_path / "present").touch()
        (tmp_path / "directory").mkdir()
        script = "print('present')\nprint('missing')\nprint('directory')"
        catalog = make_valid_catalog(changes=define(CommandSelection(command=(sys.executable, "-c", script))))

        with workspace_scope(catalog) as cache:
            matches = cache.discover_fileset_matches(FilesetName("changes")).unwrap()

        assert matches.partitions == (make_selection_partition("@/present", "@/missing"),)

    @pytest.mark.parametrize("script", ["pass", "print('@/')"])
    def test_discover_fileset_matches__empty_or_ineligible_source_output_has_no_matches(self, script: str) -> None:
        catalog = make_valid_catalog(changes=define(CommandSelection(command=(sys.executable, "-c", script))))

        with workspace_scope(catalog) as cache:
            matches = cache.discover_fileset_matches(FilesetName("changes")).unwrap()

        assert matches == SelectionMatches(())

    def test_enumerate_fileset__defers_source_path_checks_until_needed(self, tmp_path: Path) -> None:
        (tmp_path / "link").symlink_to("link")
        script = "print('link')\nprint('other.py')"
        catalog = make_valid_catalog(changes=define(CommandSelection(command=(sys.executable, "-c", script))))
        name = FilesetName("changes")

        with workspace_scope(catalog) as cache:
            assert cache.enumerate_fileset(name).unwrap().partitions == (
                make_selection_partition("@/link", "@/other.py"),
            )
            assert cache.match_fileset(name, ProjectPathId("@/other.py")).unwrap() == Bindings({})
            (failure,) = cache.discover_fileset_matches(name).unwrap_err()

        assert isinstance(failure, PathResolutionFailed)
        assert failure.scope == ("fileset `changes`",)

    def test_discover_fileset_matches__groups_relevant_bindings_without_rendering(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/api.py", "src/other.py", "src/core/api.py", "src/core/other.py", "src/excluded.py")
        catalog = make_valid_catalog(
            subject=define(
                difference(glob("@/src/{**package}/{*module}.py"), exact("@/src/excluded.py")), package="{package}"
            )
        )
        fileset = FilesetName("subject")

        with workspace_scope(catalog) as cache:
            assert cache.match_fileset(fileset, ProjectPathId("@/src/api.py")).unwrap() == make_bindings(package="")
            assert cache.discover_fileset_matches(fileset).unwrap().partitions == (
                make_selection_partition("@/src/api.py", "@/src/other.py", package=""),
                make_selection_partition("@/src/core/api.py", "@/src/core/other.py", package="core"),
            )
            assert cache.match_fileset(fileset, ProjectPathId("@/src/core/api.py")).unwrap() == make_bindings(
                package="core"
            )

    def test_discover_fileset_matches__reports_nested_ambiguity_without_changing_parent_scope(
        self, tmp_path: Path
    ) -> None:
        make_files(tmp_path, "src/library/storage/operations.py")
        catalog = make_valid_catalog(
            subject=define(reference("source")), source=define(ambiguous_selection(), module="{module}")
        )

        with workspace_scope(catalog) as cache:
            with error_scope("rule selection", environment=True):
                (failure,) = cache.discover_fileset_matches(FilesetName("subject")).unwrap_err()
                following = errors.UnknownFileset(fileset=FilesetName("absent"))

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.scope == ("rule selection", "fileset `subject`", "fileset `source`", "union")
        assert following.scope == ("rule selection",)

    def test_discover_fileset_matches__reports_property_failure_before_later_ambiguity(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/api.py")
        with workspace_scope(make_catalog_with_competing_failures()) as cache:
            (failure,) = cache.discover_fileset_matches(FilesetName("subject")).unwrap_err()

        assert isinstance(failure, errors.RequiredPropertyBinding)
        assert failure.scope == (
            "fileset `subject`",
            "union",
            "property selection",
            "fileset `source`",
            "file `@/src/api.py`",
            "property `package`",
        )

    def test_discover_fileset__renders_once_per_binding_group_then_regroups_complete_properties(
        self, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        make_files(tmp_path, "tests/first/test_api.py", "tests/first/nested/test_api.py", "tests/second/test_api.py")
        catalog = make_valid_catalog(
            subject=define(glob("@/tests/{*case}/**/test_{*module}.py"), target="@/src/{case}/../{module}.py")
        )
        render_spy = mocker.spy(PropertyTemplate, "render")

        with workspace_scope(catalog) as cache:
            (partition,) = cache.discover_fileset(FilesetName("subject")).unwrap()

        assert partition.properties == {"target": "@/src/api.py"}
        assert partition.files == frozenset(
            ProjectPathId(path)
            for path in ("@/tests/first/test_api.py", "@/tests/first/nested/test_api.py", "@/tests/second/test_api.py")
        )
        assert render_spy.call_count == 2

    def test_discover_fileset__render_error_reports_smallest_filename_in_binding_group(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/z.py", "src/a.py")
        catalog = make_valid_catalog(subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))

        with workspace_scope(catalog) as cache:
            (failure,) = cache.discover_fileset(FilesetName("subject")).unwrap_err()

        assert isinstance(failure, errors.RequiredPropertyBinding)
        assert failure.scope == ("fileset `subject`", "file `@/src/a.py`", "property `package`")
        assert failure.binding == "package"

    def test_discover_fileset__groups_members_by_complete_properties_in_deterministic_order(
        self, tmp_path: Path
    ) -> None:
        make_files(tmp_path, "src/b/one.py", "src/a/nested/two.py", "src/root.py", "src/a/one.py", "other.py")
        catalog = make_valid_catalog(
            subject=define(
                union(glob("@/src/{*module}/**/*.py"), glob("@/src/*.py"), exact("@/future.py")),
                module="{module?}",
                kind="code",
                empty="",
            )
        )

        with workspace_scope(catalog) as cache:
            partitions = cache.discover_fileset(FilesetName("subject")).unwrap()

        assert all(partition.fileset == "subject" for partition in partitions)
        assert [(partition.properties, partition.files) for partition in partitions] == [
            ({"kind": "code"}, frozenset({ProjectPathId("@/src/root.py"), ProjectPathId("@/future.py")})),
            (
                {"kind": "code", "module": "a"},
                frozenset({ProjectPathId("@/src/a/one.py"), ProjectPathId("@/src/a/nested/two.py")}),
            ),
            ({"kind": "code", "module": "b"}, frozenset({ProjectPathId("@/src/b/one.py")})),
        ]
        assert cache.paths_to_recheck(partitions[0].files) == frozenset({ProjectPathId("@/future.py")})

    def test_discover_fileset__empty_property_map_still_groups_members(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/first.py", "src/second.py")
        catalog = make_valid_catalog(subject=define(union(glob("@/src/*"), exact("@/missing.py"))))

        with workspace_scope(catalog) as cache:
            (partition,) = cache.discover_fileset(FilesetName("subject")).unwrap()

        assert partition.fileset == "subject"
        assert partition.properties == {}
        assert partition.files == frozenset(
            {ProjectPathId("@/missing.py"), ProjectPathId("@/src/first.py"), ProjectPathId("@/src/second.py")}
        )

    def test_discover_fileset__explicit_member_can_form_a_partition_before_it_exists(self) -> None:
        catalog = make_valid_catalog(subject=define(union(exact("@/future.py"), glob("@/src/*.py"))))
        fileset = FilesetName("subject")

        with workspace_scope(catalog) as cache:
            assert cache.match_fileset(fileset, ProjectPathId("@/future.py")).unwrap() is not None
            (partition,) = cache.discover_fileset(fileset).unwrap()
            assert partition.files == frozenset({ProjectPathId("@/future.py")})
            assert cache.file_state(ProjectPathId("@/future.py")).unwrap() == FileState.missing

    def test_discover_fileset__applies_nested_membership_and_property_constraints(self, tmp_path: Path) -> None:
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

        with workspace_scope(catalog) as cache:
            (partition,) = cache.discover_fileset(FilesetName("subject")).unwrap()

        assert partition.properties == {"kind": "selected"}
        assert partition.files == frozenset({ProjectPathId("@/src/keep.py")})

    def test_discover_fileset__propagates_ambiguity_of_existing_member(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/library/storage/operations.py")
        catalog = make_valid_catalog(subject=define(ambiguous_selection(), module="{module}"))

        with workspace_scope(catalog) as cache:
            (failure,) = cache.discover_fileset(FilesetName("subject")).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.identity == "@/src/library/storage/operations.py"
        assert failure.scope == ("fileset `subject`", "union")

    def test_discover_fileset__subsequent_queries_observe_filesystem_changes(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/*.py")))
        fileset = FilesetName("subject")
        with workspace_scope(catalog) as cache:
            assert cache.discover_fileset(fileset).unwrap() == ()

            make_files(tmp_path, "src/first.py")
            assert cache.discover_fileset(fileset).unwrap() == ()

        with workspace_scope(catalog) as cache:
            (partition,) = cache.discover_fileset(fileset).unwrap()
            assert partition.files == frozenset({ProjectPathId("@/src/first.py")})

        (tmp_path / "src/first.py").rename(tmp_path / "src/renamed.py")
        with workspace_scope(catalog) as cache:
            (partition,) = cache.discover_fileset(fileset).unwrap()
            assert partition.files == frozenset({ProjectPathId("@/src/renamed.py")})

        (tmp_path / "src/renamed.py").unlink()
        with workspace_scope(catalog) as cache:
            assert cache.discover_fileset(fileset).unwrap() == ()


@pytest.mark.usefixtures("project_settings")
class TestDiscoverSelection:
    def test_empty_selection_returns_no_matches(self, tmp_path: Path) -> None:
        make_files(tmp_path, "unclassified.py")

        assert discover_matches(make_valid_catalog(), union()).unwrap() == SelectionMatches(())

    def test_property_selector_renders_once_per_binding_group_before_binding_individual_identities(
        self, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        make_files(tmp_path, "src/z.py", "src/a/child.py", "src/a.py", "other.py")
        catalog = make_valid_catalog(
            source=define(union(glob("@/src/{*module}/**/*.py"), glob("@/src/*.py")), module="{module?}")
        )
        selection = select("source", module=variable("M", optional=True), identity=variable("P"))
        render_spy = mocker.spy(PropertyTemplate, "render")

        matches = discover_matches(catalog, selection).unwrap()

        assert matches.partitions == (
            make_selection_partition("@/src/a.py", M=MISSING, P="@/src/a.py"),
            make_selection_partition("@/src/a/child.py", M="a", P="@/src/a/child.py"),
            make_selection_partition("@/src/z.py", M=MISSING, P="@/src/z.py"),
        )
        assert render_spy.call_count == 2

    def test_union_deduplicates_existing_matches_and_keeps_explicit_missing_paths(self, tmp_path: Path) -> None:
        make_files(tmp_path, "a.py", "b.py", "other.txt")
        catalog = make_valid_catalog(
            first=define(glob("@/*.py")), second=define(union(exact("@/a.py"), exact("@/future.py")))
        )

        assert discover_matches(catalog, union(reference("first"), reference("second"))).unwrap().partitions == (
            make_selection_partition("@/a.py", "@/b.py", "@/future.py"),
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

    def test_bare_reference_skips_unselected_filesets(self, tmp_path: Path) -> None:
        make_files(tmp_path, "selected/a.py", "src/library/storage/operations.py")
        catalog = make_valid_catalog(
            source=define(glob("@/selected/*.py")),
            unused=define(ambiguous_selection(), module="{module}"),
        )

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

    def test_rule_ambiguity_reports_smallest_conflicting_identity(self, tmp_path: Path) -> None:
        make_files(tmp_path, "z.py", "a.py")
        catalog = make_valid_catalog(
            first=define(glob("@/*"), module="library"), second=define(reference("first"), module="storage")
        )
        selection = select(None, module=variable("M"))

        (failure,) = discover_matches(catalog, selection).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.identity == "@/a.py"
        assert failure.scope == ("rule selection", "property selection")

    @pytest.mark.parametrize(
        "selection",
        [intersection(reference("first"), reference("invalid")), difference(reference("first"), reference("invalid"))],
    )
    @pytest.mark.parametrize("first_exists", [False, True])
    def test_discovers_all_selected_operands_even_if_first_has_no_members(
        self, tmp_path: Path, selection: SelectionExpression, first_exists: bool
    ) -> None:
        make_files(tmp_path, "src/library/storage/operations.py")
        if first_exists:
            make_files(tmp_path, "a.py")
        catalog = make_valid_catalog(
            first=define(glob("@/a.py")), invalid=define(ambiguous_selection(), module="{module}")
        )

        expected = (make_selection_partition("@/a.py"),) if first_exists else ()
        assert discover_matches(catalog, reference("first")).unwrap().partitions == expected

        (failure,) = discover_matches(catalog, selection).unwrap_err()
        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.scope == ("rule selection", "fileset `invalid`", "union")

    def test_subsequent_queries_observe_filesystem_changes(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(source=define(glob("@/src/*.py")))
        selection = reference("source")
        assert discover_matches(catalog, selection).unwrap() == SelectionMatches(())

        make_files(tmp_path, "src/first.py")
        assert discover_matches(catalog, selection).unwrap().partitions == (
            make_selection_partition("@/src/first.py"),
        )

        (tmp_path / "src/first.py").rename(tmp_path / "src/renamed.py")
        assert discover_matches(catalog, selection).unwrap().partitions == (
            make_selection_partition("@/src/renamed.py"),
        )

        (tmp_path / "src/renamed.py").unlink()
        assert discover_matches(catalog, selection).unwrap() == SelectionMatches(())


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

    def test_checks_metadata_without_opening_the_file(self, tmp_path: Path, mocker: MockerFixture) -> None:
        make_files(tmp_path, "a.py")
        opened = mocker.spy(Path, "open")

        assert file_state(ProjectPathId("@/a.py")).unwrap() == FileState.present
        opened.assert_not_called()

    @pytest.mark.parametrize(
        ("target", "expected"), [("file", FileState.present), ("missing", FileState.missing), ("directory", None)]
    )
    def test_follows_link_to_classify_target(self, tmp_path: Path, target: str, expected: FileState | None) -> None:
        make_files(tmp_path, "file")
        (tmp_path / "directory").mkdir()
        (tmp_path / "link").symlink_to(target)

        assert file_state(ProjectPathId("@/link")).unwrap() == expected

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO creation is unavailable.")
    def test_nonregular_entry_has_no_state(self, tmp_path: Path) -> None:
        os.mkfifo(tmp_path / "pipe.py")

        assert file_state(ProjectPathId("@/pipe.py")).unwrap() is None

    def test_propagates_access_failure(self, mocker: MockerFixture) -> None:
        mocker.patch.object(Path, "stat", side_effect=PermissionError("permission denied"))

        assert file_state(ProjectPathId("@/locked.py")).is_err(PathResolutionFailed)


class TestResolvedFileState:
    @pytest.mark.parametrize(
        ("name", "state"),
        [("file", FileState.present), ("missing", FileState.missing), ("file/child", FileState.missing), (".", None)],
    )
    def test_classifies_resolved_path(self, tmp_path: Path, name: str, state: FileState | None) -> None:
        make_files(tmp_path, "file")

        assert _resolved_file_state(ResolvedProjectPath(tmp_path / name)).unwrap() == state

    def test_reports_metadata_failure(self, tmp_path: Path, mocker: MockerFixture) -> None:
        mocker.patch.object(Path, "stat", side_effect=PermissionError("permission denied"))

        (error,) = _resolved_file_state(ResolvedProjectPath(tmp_path / "locked.py")).unwrap_err()

        assert isinstance(error, PathResolutionFailed)
        assert error.path == str(tmp_path / "locked.py")
        assert error.reason == "permission denied"
        assert isinstance(error.cause, PermissionError)


@pytest.mark.usefixtures("project_settings")
class TestReadFileDigests:
    def test_reads_current_files_without_changing_cached_states(self, tmp_path: Path) -> None:
        path = ProjectPathId("@/new")
        cache = FilesetCache()

        with fileset_cache.scope(cache):
            assert cache.file_state(path).unwrap() == FileState.missing
            (tmp_path / "new").write_bytes(b"data")
            assert read_file_digests([path]).unwrap() == {path: hashlib.sha256(b"data").digest()}
            assert cache.file_state(path).unwrap() == FileState.missing

    def test_empty_input(self) -> None:
        assert read_file_digests([]).unwrap() == {}

    def test_reads_distinct_regular_files_once_in_path_order(self, tmp_path: Path, mocker: MockerFixture) -> None:
        data = b"\x00\xff\r\n"
        (tmp_path / "binary").write_bytes(data)
        (tmp_path / "empty").touch()
        (tmp_path / "directory").mkdir()
        binary, empty = ProjectPathId("@/binary"), ProjectPathId("@/empty")
        missing, directory = ProjectPathId("@/missing"), ProjectPathId("@/directory")
        opened = mocker.spy(Path, "open")

        result = read_file_digests(iter([missing, empty, binary, directory, binary, missing])).unwrap()

        assert list(result.items()) == [
            (binary, hashlib.sha256(data).digest()),
            (empty, hashlib.sha256(b"").digest()),
            (missing, None),
        ]
        assert [call.args[0] for call in opened.call_args_list] == [tmp_path / "binary", tmp_path / "empty"]

    def test_reads_current_contents_on_each_call(self, tmp_path: Path) -> None:
        path = ProjectPathId("@/a")
        (tmp_path / "a").write_bytes(b"old")
        assert read_file_digests([path]).unwrap() == {path: hashlib.sha256(b"old").digest()}

        (tmp_path / "a").write_bytes(b"new")
        assert read_file_digests([path]).unwrap() == {path: hashlib.sha256(b"new").digest()}

    def test_reads_link_targets_under_their_lexical_identities(self, tmp_path: Path, mocker: MockerFixture) -> None:
        (tmp_path / "src").mkdir()
        (tmp_path / "src/target").write_bytes(b"data")
        (tmp_path / "alias").symlink_to("src")
        (tmp_path / "link").symlink_to("src/target")
        (tmp_path / "dangling").symlink_to("missing")
        resolve = mocker.spy(Path, "resolve")
        alias, link, dangling = ProjectPathId("@/alias/target"), ProjectPathId("@/link"), ProjectPathId("@/dangling")
        digest = hashlib.sha256(b"data").digest()

        assert read_file_digests([alias, link, dangling]).unwrap() == {alias: digest, link: digest, dangling: None}
        resolve.assert_not_called()

    def test_stops_at_first_path_failure(self, tmp_path: Path, mocker: MockerFixture) -> None:
        make_files(tmp_path, "a", "c")
        (tmp_path / "b").symlink_to("b")
        opened = mocker.spy(Path, "open")

        result = read_file_digests([ProjectPathId("@/c"), ProjectPathId("@/b"), ProjectPathId("@/a")])

        (failure,) = result.unwrap_err()
        assert isinstance(failure, PathResolutionFailed)
        assert failure.path == str(tmp_path / "b")
        assert [call.args[0] for call in opened.call_args_list] == [tmp_path / "a"]

    @pytest.mark.parametrize(("owner", "method"), [(Path, "open"), (hashlib, "file_digest")], ids=["open", "read"])
    def test_reports_failed_file_access(
        self, tmp_path: Path, mocker: MockerFixture, owner: object, method: str
    ) -> None:
        make_files(tmp_path, "a", "b")
        cause = OSError("read failed")
        operation = mocker.patch.object(owner, method, side_effect=cause)

        (error,) = read_file_digests([ProjectPathId("@/b"), ProjectPathId("@/a")]).unwrap_err()

        assert isinstance(error, FileReadFailed)
        assert error.path == "@/a"
        assert error.reason == str(cause)
        assert error.cause == cause
        operation.assert_called_once()
