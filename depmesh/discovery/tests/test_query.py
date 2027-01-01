from __future__ import annotations

from pathlib import Path

import pytest
from llm_tool_cli.paths import PathInput, ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from pytest_mock import MockerFixture

from depmesh.discovery import errors, validate_relations
from depmesh.discovery.entities import QueryResult, RelationPair
from depmesh.discovery.query import (
    _discover_rule_endpoints,
    collect_dependency_matches,
    discover_all_relation_pairs,
    discover_relation_pairs,
    discover_relation_paths,
    matches_relation_pair,
    query_fileset_dependencies,
    query_identity_dependencies,
    resolve_dependency_matches,
)
from depmesh.discovery.tests.make import make_relation, make_rule
from depmesh.domain.entities import ArtifactId, Dependency, FileState, RelationId
from depmesh.filesets import FilesetDefinition, GlobSelection, PropertySelection, Selection, SelectionExpression
from depmesh.filesets import errors as fileset_errors
from depmesh.filesets.entities import BindingName
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    difference,
    exact,
    glob,
    intersection,
    make_files,
    make_selection_partition,
    make_valid_catalog,
    reference,
    select,
    union,
    variable,
    workspace_scope,
)


@pytest.fixture
def ambiguous_fileset(tmp_path: Path) -> FilesetDefinition:
    make_files(tmp_path, "src/library/storage/operations.py")
    return define(ambiguous_selection(), module="{module}")


def grouped_paths(result: QueryResult) -> dict[RelationId, list[ArtifactId]]:
    return {
        relation_id: [dependency.artifact for dependency in dependencies]
        for relation_id, dependencies in result.grouped_by_relation_id().items()
    }


@pytest.mark.usefixtures("project_settings")
class TestCollectDependencyMatches:
    def test_accumulates_repeated_rules_without_replacing_prior_matches(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/source")), target=define(exact("@/target")))
        rule = make_rule(reference("source"), reference("target"))
        relations = (make_relation(rules=(rule, rule)),)
        validate_relations(catalog, relations).unwrap()
        target = ProjectPathId("@/target")
        matches = {target: {RelationId("tests")}}

        with workspace_scope(catalog):
            collect_dependency_matches(
                relations,
                ProjectPathId("@/source"),
                relation_ids={RelationId("tested_by"), RelationId("tests")},
                matches=matches,
            ).unwrap()

        assert matches == {target: {RelationId("tested_by"), RelationId("tests")}}


@pytest.mark.usefixtures("project_settings")
class TestResolveDependencyMatches:
    def test_omits_ineligible_paths_and_retains_missing_files(self, tmp_path: Path) -> None:
        (tmp_path / "folder").mkdir()
        relation = RelationId("tests")
        matches = {ProjectPathId("@/folder"): {relation}, ProjectPathId("@/future"): {relation}}

        with workspace_scope():
            result = resolve_dependency_matches(matches).unwrap()

        assert result.dependencies == (
            Dependency(relation=relation, artifact=ArtifactId("@/future"), state=FileState.missing),
        )

    def test_propagates_file_state_failure(self, tmp_path: Path) -> None:
        (tmp_path / "linked").symlink_to("linked")

        with workspace_scope():
            result = resolve_dependency_matches({ProjectPathId("@/linked"): {RelationId("tests")}})

        assert result.is_err(PathResolutionFailed)


@pytest.mark.usefixtures("project_settings")
class TestQueryIdentityDependencies:
    @pytest.mark.parametrize(
        ("relation_ids", "expected"),
        [({RelationId("tested_by")}, {"tested_by": ["@/target.py"]}), (set(), {})],
    )
    def test_does_not_evaluate_unselected_relation_rules(
        self,
        tmp_path: Path,
        relation_ids: set[RelationId],
        expected: dict[str, list[str]],
        ambiguous_fileset: FilesetDefinition,
    ) -> None:
        make_files(tmp_path, "source.py", "target.py")
        catalog = make_valid_catalog(
            source=define(exact("@/source.py")),
            target=define(exact("@/target.py")),
            invalid=ambiguous_fileset,
        )
        invalid = make_rule(reference("source"), reference("invalid"))
        valid = make_rule(reference("source"), reference("target"))
        relations = (
            make_relation("governs", "governed_by", rules=(invalid,)),
            make_relation(rules=(valid,)),
        )
        validate_relations(catalog, relations).unwrap()

        with workspace_scope(catalog):
            result = query_identity_dependencies(
                relations, ProjectPathId("@/source.py"), relation_ids=relation_ids
            ).unwrap()

        assert grouped_paths(result) == expected


@pytest.mark.usefixtures("project_settings")
class TestDiscoverRelationPaths:
    def test_no_rules_yields_no_paths(self) -> None:
        with workspace_scope():
            paths = discover_relation_paths(make_relation()).unwrap()

        assert paths == frozenset()

    def test_unions_eligible_paths_from_all_rule_endpoints_and_skips_unrelated_filesets(
        self, tmp_path: Path, ambiguous_fileset: FilesetDefinition
    ) -> None:
        make_files(tmp_path, "src/app.py", "src/cli.py")
        catalog = make_valid_catalog(
            source=define(glob("@/src/*.py")),
            target=define(union(exact("@/future.md"), exact("@/src"))),
            report=define(exact("@/report.md")),
            unrelated=ambiguous_fileset,
        )
        first = make_rule(reference("source"), reference("target"))
        second = make_rule(reference("target"), reference("report"))
        relation = make_relation(rules=(first, second))
        validate_relations(catalog, (relation,)).unwrap()

        with workspace_scope(catalog):
            paths = discover_relation_paths(relation).unwrap()

        assert paths == {"@/src/app.py", "@/src/cli.py", "@/future.md", "@/report.md"}

    def test_keeps_unmatched_paths_and_reuses_fileset_discovery_for_pairs(
        self, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        make_files(tmp_path, "src/app.py", "src/cli.py", "test_app.py", "test_other.py")
        catalog = make_valid_catalog(
            source=define(glob("@/src/{*module}.py"), module="{module}"),
            target=define(glob("@/test_{*module}.py"), module="{module}"),
        )
        rule = make_rule(select("source", module=variable("M")), select("target", module=variable("M")))
        relation = make_relation(rules=(rule,))
        validate_relations(catalog, (relation,)).unwrap()
        discover = mocker.spy(GlobSelection, "discover_matches")

        with workspace_scope(catalog):
            paths = discover_relation_paths(relation).unwrap()
            pairs = discover_relation_pairs(relation, paths).unwrap()

        assert paths == {"@/src/app.py", "@/src/cli.py", "@/test_app.py", "@/test_other.py"}
        assert pairs == {RelationPair(source=ProjectPathId("@/src/app.py"), target=ProjectPathId("@/test_app.py"))}
        assert discover.call_count == 2

    def test_reports_the_first_failure_in_rule_order(self, ambiguous_fileset: FilesetDefinition) -> None:
        catalog = make_valid_catalog(empty=define(union()), broken=ambiguous_fileset)
        first = make_rule(reference("empty"), reference("broken"), expression="empty => broken")
        second = make_rule(reference("broken"), reference("empty"), expression="broken => empty")
        relation = make_relation(rules=(first, second))
        validate_relations(catalog, (relation,)).unwrap()

        with workspace_scope(catalog):
            result = discover_relation_paths(relation)

        (failure,) = result.unwrap_err()
        assert isinstance(failure, fileset_errors.AmbiguousSelection)
        assert failure.scope == (
            "rule `empty => broken` (`tested_by`)",
            "target",
            "rule selection",
            "fileset `broken`",
            "union",
        )


@pytest.mark.usefixtures("project_settings")
class TestDiscoverRuleEndpoints:
    def test_keeps_the_two_endpoint_selections_separate(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/source")), target=define(exact("@/target")))
        rule = make_rule(reference("source"), reference("target"))

        with workspace_scope(catalog):
            source, target = _discover_rule_endpoints(RelationId("links"), rule).unwrap()

        assert source.partitions == (make_selection_partition("@/source"),)
        assert target.partitions == (make_selection_partition("@/target"),)

    @pytest.mark.parametrize(("source", "endpoint"), [("broken", "source"), ("empty", "target")])
    def test_reports_the_first_failing_endpoint(
        self, source: str, endpoint: str, ambiguous_fileset: FilesetDefinition
    ) -> None:
        catalog = make_valid_catalog(empty=define(union()), broken=ambiguous_fileset)
        rule = make_rule(reference(source), reference("broken"), expression=f"{source} => broken")

        with workspace_scope(catalog):
            (failure,) = _discover_rule_endpoints(RelationId("links"), rule).unwrap_err()

        assert isinstance(failure, fileset_errors.AmbiguousSelection)
        assert failure.scope[:2] == (f"rule `{source} => broken` (`links`)", endpoint)


@pytest.mark.usefixtures("project_settings")
class TestDiscoverAllRelationPairs:
    def test_empty_relation(self) -> None:
        with workspace_scope():
            assert discover_all_relation_pairs(make_relation()).unwrap() == set()

    def test_joins_equal_bindings_without_rebuilding_partitions_per_member(
        self, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        make_files(
            tmp_path, "src/a/x.py", "src/a/y.py", "src/b/x.py", "tests/a/one.py", "tests/a/two.py", "tests/c/x.py"
        )
        catalog = make_valid_catalog(
            source=define(glob("@/src/{*module}/*.py"), module="{module}"),
            target=define(glob("@/tests/{*module}/*.py"), module="{module}"),
        )
        rule = make_rule(select("source", module=variable("M")), select("target", module=variable("M")))
        relation = make_relation(rules=(rule,))
        validate_relations(catalog, (relation,)).unwrap()
        discover = mocker.spy(PropertySelection, "discover_matches")

        with workspace_scope(catalog):
            pairs = discover_all_relation_pairs(relation).unwrap()

        assert pairs == {
            RelationPair(ProjectPathId(f"@/src/a/{source}.py"), ProjectPathId(f"@/tests/a/{target}.py"))
            for source in ("x", "y")
            for target in ("one", "two")
        }
        assert discover.call_count == 2

    def test_combines_overlapping_rules_and_retains_self_pairs(self, tmp_path: Path) -> None:
        make_files(tmp_path, "shared", "other")
        catalog = make_valid_catalog(shared=define(exact("@/shared")), other=define(exact("@/other")))
        first = make_rule(reference("shared"), reference("shared"))
        second = make_rule(reference("shared"), union(reference("shared"), reference("other")))
        relation = make_relation(rules=(first, second))
        shared = ProjectPathId("@/shared")

        with workspace_scope(catalog):
            pairs = discover_all_relation_pairs(relation).unwrap()

        assert pairs == {RelationPair(shared, shared), RelationPair(shared, ProjectPathId("@/other"))}

    def test_supplies_missing_paths_from_other_rules_without_enumerating_them_as_glob_counterparts(
        self, tmp_path: Path
    ) -> None:
        make_files(tmp_path, "src/live.py", "tests/live.py")
        catalog = make_valid_catalog(
            sources=define(glob("@/src/*.py")),
            targets=define(glob("@/tests/*.py")),
            future=define(union(exact("@/src/future.py"), exact("@/tests/future.py"))),
            empty=define(union()),
        )
        relation = make_relation(
            rules=(
                make_rule(reference("sources"), reference("targets")),
                make_rule(reference("future"), reference("empty")),
            )
        )
        source = ProjectPathId("@/src/live.py")
        target = ProjectPathId("@/tests/live.py")

        with workspace_scope(catalog):
            pairs = discover_all_relation_pairs(relation).unwrap()

        assert pairs == {
            RelationPair(source, target),
            RelationPair(ProjectPathId("@/src/future.py"), target),
            RelationPair(source, ProjectPathId("@/tests/future.py")),
        }

    @pytest.mark.parametrize("alias_first", [False, True])
    def test_rechecks_an_alias_supplied_by_another_rule_even_without_a_counterpart(
        self, tmp_path: Path, alias_first: bool
    ) -> None:
        make_files(tmp_path, "file.py", "README.md")
        (tmp_path / "alias").symlink_to(".")
        catalog = make_valid_catalog(
            supplied=define(exact("@/alias/file.py")),
            python=define(glob("@/**/*.py")),
            readme=define(exact("@/README.md")),
        )
        contribute = make_rule(union(), reference("supplied"))
        connect = make_rule(reference("python"), reference("readme"))
        relation = make_relation(rules=(contribute, connect) if alias_first else (connect, contribute))
        validate_relations(catalog, (relation,)).unwrap()

        with workspace_scope(catalog):
            pairs = discover_all_relation_pairs(relation).unwrap()

        assert pairs == {
            RelationPair(ProjectPathId("@/file.py"), ProjectPathId("@/README.md")),
            RelationPair(ProjectPathId("@/alias/file.py"), ProjectPathId("@/README.md")),
        }

    def test_reports_the_first_ambiguity_when_supplying_missing_paths_to_other_rules(self) -> None:
        catalog = make_valid_catalog(
            future=define(union(exact("@/src/z.py"), exact("@/src/a.py"))),
            ambiguous=define(union(glob("@/src/{*module}"), glob("@/src/{*module}.py")), module="{module}"),
            target=define(exact("@/target")),
        )
        first = make_rule(reference("future"), reference("target"))
        second = make_rule(reference("ambiguous"), reference("target"), expression="ambiguous => target")

        with workspace_scope(catalog):
            result = discover_all_relation_pairs(make_relation(rules=(first, second)))

        (failure,) = result.unwrap_err()
        assert isinstance(failure, fileset_errors.AmbiguousSelection)
        assert failure.identity == "@/src/a.py"
        assert failure.scope[:2] == ("rule `ambiguous => target` (`tested_by`)", "source")

    def test_propagates_a_later_rule_failure_even_after_finding_pairs(
        self, tmp_path: Path, ambiguous_fileset: FilesetDefinition
    ) -> None:
        make_files(tmp_path, "source", "target")
        catalog = make_valid_catalog(
            source=define(exact("@/source")),
            target=define(exact("@/target")),
            broken=ambiguous_fileset,
        )
        first = make_rule(reference("source"), reference("target"))
        second = make_rule(reference("source"), reference("broken"), expression="source => broken")

        with workspace_scope(catalog):
            result = discover_all_relation_pairs(make_relation(rules=(first, second)))

        (failure,) = result.unwrap_err()
        assert isinstance(failure, fileset_errors.AmbiguousSelection)
        assert failure.scope[:2] == ("rule `source => broken` (`tested_by`)", "target")


@pytest.mark.usefixtures("project_settings")
class TestDiscoverRelationPairs:
    @pytest.mark.parametrize(
        ("paths", "expected"),
        [
            (set(), set()),
            ({"@/unrelated"}, set()),
            ({"@/spec"}, {("@/spec", "@/code")}),
            ({"@/code"}, {("@/spec", "@/code"), ("@/code", "@/test")}),
            ({"@/test"}, {("@/code", "@/test")}),
        ],
        ids=["empty", "unrelated", "source", "middle", "target"],
    )
    def test_returns_only_direct_pairs_touching_the_inputs_in_rule_order(
        self, paths: set[str], expected: set[tuple[str, str]]
    ) -> None:
        catalog = make_valid_catalog(
            spec=define(exact("@/spec")), code=define(exact("@/code")), test=define(exact("@/test"))
        )
        relation = make_relation(
            "links",
            "linked_by",
            rules=(make_rule(reference("spec"), reference("code")), make_rule(reference("code"), reference("test"))),
        )
        validate_relations(catalog, (relation,)).unwrap()

        with workspace_scope(catalog):
            pairs = discover_relation_pairs(relation, {ProjectPathId(path) for path in paths}).unwrap()

        assert pairs == {
            RelationPair(source=ProjectPathId(source), target=ProjectPathId(target)) for source, target in expected
        }

    def test_deduplicates_repeated_rules_and_both_directions_including_self_pairs(self) -> None:
        catalog = make_valid_catalog(
            source=define(exact("@/source")),
            target=define(union(reference("source"), exact("@/target"))),
        )
        rule = make_rule(reference("source"), reference("target"))
        relation = make_relation(rules=(rule, rule))
        validate_relations(catalog, (relation,)).unwrap()
        source = ProjectPathId("@/source")
        target = ProjectPathId("@/target")

        with workspace_scope(catalog):
            pairs = discover_relation_pairs(relation, {source, target}).unwrap()

        assert pairs == {RelationPair(source=source, target=source), RelationPair(source=source, target=target)}

    def test_matches_missing_glob_inputs_only_to_targets_with_equal_bindings(self, tmp_path: Path) -> None:
        make_files(tmp_path, "test_app.py", "test_cli.py")
        catalog = make_valid_catalog(
            source=define(glob("@/src/{*module}.py"), module="{module}"),
            target=define(glob("@/test_{*module}.py"), module="{module}"),
        )
        rule = make_rule(select("source", module=variable("M")), select("target", module=variable("M")))
        relation = make_relation(rules=(rule,))
        validate_relations(catalog, (relation,)).unwrap()
        app = ProjectPathId("@/src/app.py")
        cli = ProjectPathId("@/src/cli.py")

        with workspace_scope(catalog):
            pairs = discover_relation_pairs(relation, frozenset({app, cli})).unwrap()

        assert pairs == {
            RelationPair(source=app, target=ProjectPathId("@/test_app.py")),
            RelationPair(source=cli, target=ProjectPathId("@/test_cli.py")),
        }

    def test_propagates_the_first_rule_failure_in_path_order_without_partial_results(self) -> None:
        catalog = make_valid_catalog(
            source=define(exact("@/a.md")),
            target=define(exact("@/b.md")),
            ambiguous=define(union(exact("@/z.py"), exact("@/c.py"), glob("@/{*module}.py")), module="{module?}"),
        )
        valid = make_rule(reference("source"), reference("target"))
        invalid = make_rule(reference("target"), reference("ambiguous"), expression="target => ambiguous")
        relation = make_relation(rules=(valid, invalid))
        validate_relations(catalog, (relation,)).unwrap()
        paths = dict.fromkeys(ProjectPathId(path) for path in ("@/z.py", "@/c.py", "@/a.md")).keys()

        with workspace_scope(catalog):
            result = discover_relation_pairs(relation, paths)

        (failure,) = result.unwrap_err()
        assert isinstance(failure, fileset_errors.AmbiguousSelection)
        assert failure.identity == "@/c.py"
        assert failure.scope[:2] == ("rule `target => ambiguous` (`tested_by`)", "target")
        assert {} in (failure.first, failure.second)
        assert {BindingName("module"): "c"} in (failure.first, failure.second)


@pytest.mark.usefixtures("project_settings")
class TestMatchesRelationPair:
    @pytest.mark.parametrize(
        ("source", "target", "matches"),
        [
            ("@/src/a.py", "@/test_a.py", True),
            ("@/src/a.py", "@/test_b.py", False),
            ("@/test_a.py", "@/src/a.py", False),
            ("@/src/a.py", "@/unrelated", False),
        ],
    )
    def test_checks_missing_glob_paths_in_canonical_order(self, source: str, target: str, matches: bool) -> None:
        catalog = make_valid_catalog(
            source=define(glob("@/src/{*module}.py"), module="{module}"),
            target=define(glob("@/test_{*module}.py"), module="{module}"),
        )
        rule = make_rule(select("source", module=variable("M")), select("target", module=variable("M")))
        relation = make_relation(rules=(rule,))
        validate_relations(catalog, (relation,)).unwrap()
        pair = RelationPair(ProjectPathId(source), ProjectPathId(target))

        with workspace_scope(catalog):
            assert matches_relation_pair(relation, pair).unwrap() == matches

    def test_matching_rule_does_not_hide_ambiguity_in_a_later_rule_for_missing_paths(self) -> None:
        catalog = make_valid_catalog(
            code=define(glob("@/src/{*module}.py"), module="{module}", topic="other"),
            tests=define(glob("@/tests/{*module}.py"), module="{module}"),
        )
        first = make_rule(reference("code"), reference("tests"), expression="code => tests")
        ambiguous = make_rule(
            union(select("code", module=variable("M")), select("code", topic=variable("M"))),
            select("tests", module=variable("M")),
            expression="code[module=$M] | code[topic=$M] => tests[module=$M]",
        )
        relation = make_relation(rules=(first, ambiguous))
        validate_relations(catalog, (relation,)).unwrap()
        pair = RelationPair(ProjectPathId("@/src/app.py"), ProjectPathId("@/tests/app.py"))

        with workspace_scope(catalog):
            result = matches_relation_pair(relation, pair)

        (failure,) = result.unwrap_err()
        assert isinstance(failure, fileset_errors.AmbiguousSelection)
        assert failure.identity == pair.source
        assert failure.scope[:2] == (f"rule `{ambiguous.expression}` (`tested_by`)", "source")
        assert {failure.first[BindingName("M")], failure.second[BindingName("M")]} == {"app", "other"}

    def test_rejects_directory_at_a_previous_endpoint(self, tmp_path: Path) -> None:
        (tmp_path / "target").mkdir()
        catalog = make_valid_catalog(source=define(exact("@/source")), target=define(exact("@/target")))
        relation = make_relation(rules=(make_rule(reference("source"), reference("target")),))
        pair = RelationPair(ProjectPathId("@/source"), ProjectPathId("@/target"))

        with workspace_scope(catalog):
            assert not matches_relation_pair(relation, pair).unwrap()

    def test_preserves_rule_and_endpoint_scope_for_failed_path_checks(self, tmp_path: Path) -> None:
        (tmp_path / "linked").symlink_to("linked")
        catalog = make_valid_catalog(source=define(exact("@/source")), target=define(glob("@/linked/*.py")))
        rule = make_rule(reference("source"), reference("target"), expression="source => target")
        pair = RelationPair(ProjectPathId("@/source"), ProjectPathId("@/linked/target.py"))

        with workspace_scope(catalog):
            result = matches_relation_pair(make_relation(rules=(rule,)), pair)

        (failure,) = result.unwrap_err()
        assert isinstance(failure, PathResolutionFailed)
        assert failure.scope[:2] == ("rule `source => target` (`tested_by`)", "target")


@pytest.mark.usefixtures("project_settings")
class TestQueryFilesetDependencies:
    def test_reuses_input_matches_for_missing_candidates_and_reverse_direction(self, mocker: MockerFixture) -> None:
        catalog = make_valid_catalog(explicit=define(exact("@/future.py")), python_files=define(glob("@/*.py")))
        python_files = reference("python_files")
        rule = make_rule(python_files, intersection(reference("explicit"), python_files))
        relations = (make_relation(rules=(rule,)),)
        validate_relations(catalog, relations).unwrap()
        evaluate = mocker.spy(Selection, "match_fileset_steps")

        with workspace_scope(catalog):
            result = query_fileset_dependencies(
                relations, ArtifactId("@/future.py"), relation_ids=None, cwd=None
            ).unwrap()

        assert grouped_paths(result) == {"tested_by": ["@/future.py"]}
        assert evaluate.call_count == 2

    @pytest.mark.parametrize("package_path", ["", "core/nested"])
    def test_reuses_identity_reference_rule_in_both_directions(self, tmp_path: Path, package_path: str) -> None:
        package = Path("src") / package_path
        subject = (package / "api.py").as_posix()
        test = (package / "tests/test_api.py").as_posix()
        other = (package / "tests/test_other.py").as_posix()
        make_files(tmp_path, subject, test, other)
        catalog = make_valid_catalog(
            code=define(difference(glob("@/src/**/*.py"), glob("@/src/**/tests/**/*.py"))),
            tests=define(
                glob("@/src/{**package}/tests/test_{*module}.py"),
                named_for="@/src/{package?}/{module}.py",
            ),
        )
        rule = make_rule(select("code", identity=variable("P")), select(None, named_for=variable("P")))
        relations = (make_relation(rules=(rule,)),)
        validate_relations(catalog, relations).unwrap()

        with workspace_scope(catalog):
            canonical = query_fileset_dependencies(
                relations, ArtifactId("@/" + subject), relation_ids=None, cwd=None
            ).unwrap()
        with workspace_scope(catalog):
            reverse = query_fileset_dependencies(
                relations, ArtifactId("@/" + test), relation_ids=None, cwd=None
            ).unwrap()

        assert grouped_paths(canonical) == {"tested_by": ["@/" + test]}
        assert grouped_paths(reverse) == {"tests": ["@/" + subject]}

    @pytest.mark.parametrize(
        ("relation_ids", "expected"),
        [
            (None, {"tested_by": ["@/shared.py", "@/target.py"], "tests": ["@/shared.py", "@/source.py"]}),
            ({RelationId("tested_by")}, {"tested_by": ["@/shared.py", "@/target.py"]}),
            ({RelationId("tests")}, {"tests": ["@/shared.py", "@/source.py"]}),
            (set(), {}),
            ({RelationId("owned_by")}, {}),
        ],
    )
    def test_selects_direction_ids_and_retains_self_relations(
        self, tmp_path: Path, relation_ids: set[RelationId] | None, expected: dict[str, list[str]]
    ) -> None:
        make_files(tmp_path, "shared.py", "source.py", "target.py")
        catalog = make_valid_catalog(
            shared=define(exact("@/shared.py")),
            source=define(union(reference("shared"), exact("@/source.py"))),
            target=define(union(reference("shared"), exact("@/target.py"))),
        )
        rule = make_rule(reference("source"), reference("target"))
        relations = make_relation(rules=(rule,)), make_relation("owns", "owned_by")
        validate_relations(catalog, relations).unwrap()

        with workspace_scope(catalog):
            result = query_fileset_dependencies(
                relations, ArtifactId("@/shared.py"), relation_ids=relation_ids, cwd=None
            ).unwrap()

        assert grouped_paths(result) == expected

    def test_all_applicable_rules_contribute_deduplicated_and_ordered_dependencies(self, tmp_path: Path) -> None:
        make_files(tmp_path, "source.py", "deps/z.py", "deps/a.py")
        catalog = make_valid_catalog(
            source=define(exact("@/source.py")),
            all_deps=define(glob("@/deps/*.py")),
            first=define(exact("@/deps/a.py")),
        )
        tests = (
            make_rule(reference("source"), reference("first")),
            make_rule(reference("source"), reference("all_deps")),
        )
        governs = make_rule(reference("first"), reference("source"))
        relations = make_relation(rules=tests), make_relation("governs", "governed_by", rules=(governs,))
        validate_relations(catalog, relations).unwrap()

        with workspace_scope(catalog):
            result = query_fileset_dependencies(
                relations, ArtifactId("@/source.py"), relation_ids=None, cwd=None
            ).unwrap()

        assert result.dependencies == (
            Dependency(
                relation=RelationId("governed_by"), artifact=ArtifactId("@/deps/a.py"), state=FileState.present
            ),
            Dependency(relation=RelationId("tested_by"), artifact=ArtifactId("@/deps/a.py"), state=FileState.present),
            Dependency(relation=RelationId("tested_by"), artifact=ArtifactId("@/deps/z.py"), state=FileState.present),
        )

    def test_explicit_dependency_keeps_its_identity_when_file_state_changes(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(source=define(exact("@/source.py")), target=define(exact("@/dependency.py")))
        rule = make_rule(reference("source"), reference("target"))
        relations = (make_relation(rules=(rule,)),)
        validate_relations(catalog, relations).unwrap()

        def dependency() -> Dependency:
            with workspace_scope(catalog):
                (match,) = (
                    query_fileset_dependencies(relations, ArtifactId("@/source.py"), relation_ids=None, cwd=None)
                    .unwrap()
                    .dependencies
                )
            return match

        missing = Dependency(
            relation=RelationId("tested_by"), artifact=ArtifactId("@/dependency.py"), state=FileState.missing
        )
        assert dependency() == missing

        make_files(tmp_path, "dependency.py")
        assert dependency() == missing.replace(state=FileState.present)

        (tmp_path / "dependency.py").unlink()
        assert dependency() == missing

    @pytest.mark.parametrize(
        ("selection", "includes_missing"),
        [
            (intersection(reference("explicit"), reference("python_files")), True),
            (difference(reference("explicit"), reference("python_files")), False),
        ],
        ids=["intersection", "difference"],
    )
    def test_composed_selection_matches_missing_path_in_both_directions(
        self, tmp_path: Path, selection: SelectionExpression, includes_missing: bool
    ) -> None:
        make_files(tmp_path, "source.py", "deps/existing.py")
        catalog = make_valid_catalog(
            source=define(exact("@/source.py")),
            explicit=define(exact("@/deps/future.py")),
            python_files=define(glob("@/deps/*.py")),
            target=define(selection),
        )
        rule = make_rule(reference("source"), reference("target"))
        relations = (make_relation(rules=(rule,)),)
        validate_relations(catalog, relations).unwrap()

        with workspace_scope(catalog):
            forward = query_fileset_dependencies(
                relations, ArtifactId("@/source.py"), relation_ids=None, cwd=None
            ).unwrap()
        with workspace_scope(catalog):
            reverse = query_fileset_dependencies(
                relations, ArtifactId("@/deps/future.py"), relation_ids=None, cwd=None
            ).unwrap()

        missing = Dependency(
            relation=RelationId("tested_by"), artifact=ArtifactId("@/deps/future.py"), state=FileState.missing
        )
        present = Dependency(relation=RelationId("tests"), artifact=ArtifactId("@/source.py"), state=FileState.present)
        assert forward.dependencies == ((missing,) if includes_missing else ())
        assert reverse.dependencies == ((present,) if includes_missing else ())

    @pytest.mark.parametrize("artifact", ["@/source.py", "@/deps/future.py"], ids=["forward", "reverse"])
    def test_union_reports_ambiguous_missing_path_in_both_directions(self, tmp_path: Path, artifact: str) -> None:
        make_files(tmp_path, "source.py")
        catalog = make_valid_catalog(
            source=define(exact("@/source.py")),
            target=define(union(exact("@/deps/future.py"), glob("@/deps/{*module}.py")), module="{module?}"),
        )
        rule = make_rule(reference("source"), reference("target"))
        relations = (make_relation(rules=(rule,)),)
        validate_relations(catalog, relations).unwrap()

        with workspace_scope(catalog):
            result = query_fileset_dependencies(relations, ArtifactId(artifact), relation_ids=None, cwd=None)

        (failure,) = result.unwrap_err()
        assert isinstance(failure, fileset_errors.AmbiguousSelection)
        assert failure.identity == "@/deps/future.py"
        assert {} in (failure.first, failure.second)
        assert {BindingName("module"): "future"} in (failure.first, failure.second)

    @pytest.mark.parametrize("form", ["absolute", "relative", "root_anchored"])
    def test_normalizes_input_paths_before_matching(self, tmp_path: Path, form: str) -> None:
        make_files(tmp_path, "src/a.py", "target.md")
        catalog = make_valid_catalog(source=define(exact("@/src/a.py")), target=define(exact("@/target.md")))
        rule = make_rule(reference("source"), reference("target"))
        relations = (make_relation(rules=(rule,)),)
        validate_relations(catalog, relations).unwrap()
        artifact = {"absolute": str(tmp_path / "src/a.py"), "relative": "./a.py", "root_anchored": "@/src/./a.py"}[
            form
        ]

        with workspace_scope(catalog):
            result = query_fileset_dependencies(
                relations, ArtifactId(artifact), relation_ids=None, cwd=PathInput(tmp_path / "src")
            ).unwrap()

        assert grouped_paths(result) == {"tested_by": ["@/target.md"]}

    def test_rejects_invalid_input_path(self) -> None:
        assert query_fileset_dependencies((), ArtifactId("@/../outside.py"), relation_ids=None, cwd=None).is_err(
            InvalidProjectPath
        )

    def test_empty_declarations_return_no_dependencies(self) -> None:
        with workspace_scope():
            result = query_fileset_dependencies((), ArtifactId("@/a.py"), relation_ids=None, cwd=None).unwrap()

        assert result.dependencies == ()

    def test_reports_first_unknown_filter_before_path_normalization(self) -> None:
        result = query_fileset_dependencies(
            (make_relation(),),
            ArtifactId("@/../outside.py"),
            relation_ids={RelationId("tests"), RelationId("zeta"), RelationId("absent")},
            cwd=None,
        )

        assert result.unwrap_err() == [errors.UnknownRelationFilter(relation="absent")]

    @pytest.mark.parametrize(("artifact", "direction"), [("@/source.py", "tested_by"), ("@/ambiguous.md", "tests")])
    def test_reports_failed_rule_under_its_canonical_relation_in_both_directions(
        self, tmp_path: Path, artifact: str, direction: str
    ) -> None:
        make_files(tmp_path, "source.py", "doc.md", "ambiguous.md")
        catalog = make_valid_catalog(
            source=define(exact("@/source.py"), module="library"),
            valid=define(exact("@/doc.md")),
            first=define(exact("@/ambiguous.md"), topic="library"),
            second=define(reference("first"), topic="storage"),
        )
        valid = make_rule(reference("source"), reference("valid"))
        ambiguous = make_rule(
            select("source", module=variable("M")),
            union(select("first", topic=variable("M")), select("second", topic=variable("M"))),
            expression="source[module=$M] => first[topic=$M] | second[topic=$M]",
        )
        relations = (
            make_relation("links", "linked_by", rules=(valid,)),
            make_relation(rules=(valid, ambiguous)),
        )
        validate_relations(catalog, relations).unwrap()

        with workspace_scope(catalog):
            result = query_fileset_dependencies(
                relations, ArtifactId(artifact), relation_ids={RelationId(direction)}, cwd=None
            )
        (failure,) = result.unwrap_err()

        assert isinstance(failure, fileset_errors.AmbiguousSelection)
        assert failure.identity == "@/ambiguous.md"
        assert failure.scope == (
            "rule `source[module=$M] => first[topic=$M] | second[topic=$M]` (`tested_by`)",
            "target",
            "rule selection",
            "union",
        )
        assert {failure.first[BindingName("M")], failure.second[BindingName("M")]} == {"library", "storage"}

    def test_subsequent_queries_reflect_filesystem_mutations(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(source=define(exact("@/source.py")), target=define(glob("@/docs/*.md")))
        rule = make_rule(reference("source"), reference("target"))
        relations = (make_relation(rules=(rule,)),)
        validate_relations(catalog, relations).unwrap()

        def query() -> dict[RelationId, list[ArtifactId]]:
            with workspace_scope(catalog):
                result = query_fileset_dependencies(
                    relations, ArtifactId("@/source.py"), relation_ids=None, cwd=None
                ).unwrap()
            return grouped_paths(result)

        assert query() == {}

        make_files(tmp_path, "docs/first.md")
        assert query() == {"tested_by": ["@/docs/first.md"]}

        (tmp_path / "docs/first.md").rename(tmp_path / "docs/renamed.md")
        assert query() == {"tested_by": ["@/docs/renamed.md"]}

        (tmp_path / "docs/renamed.md").unlink()
        assert query() == {}
