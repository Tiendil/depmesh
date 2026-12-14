from __future__ import annotations

from pathlib import Path

import pytest
from llm_tool_cli.paths import PathInput
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.discovery import errors, query_fileset_dependencies, validate_relation_rules
from depmesh.discovery.entities import QueryResult
from depmesh.discovery.query import normalize_input_artifacts, selected_relation_ids
from depmesh.discovery.tests.make import make_relation_pair, make_rule
from depmesh.domain.entities import ArtifactId, Dependency, FileState, Relation, RelationId
from depmesh.filesets import FilesetDiscovery, SelectionExpression
from depmesh.filesets import errors as fileset_errors
from depmesh.filesets.entities import BindingName
from depmesh.filesets.tests.make import (
    define,
    difference,
    exact,
    glob,
    intersection,
    make_files,
    make_valid_catalog,
    reference,
    select,
    union,
    variable,
    workspace_scope,
)


def grouped_paths(result: QueryResult) -> dict[RelationId, list[ArtifactId]]:
    return {
        relation: [dependency.dependency for dependency in dependencies]
        for relation, dependencies in result.grouped().items()
    }


@pytest.mark.usefixtures("project_settings")
class TestNormalizeInputArtifacts:
    @pytest.mark.parametrize("base", [None, "nested"])
    def test_rejects_empty_path_with_shared_diagnostic(self, tmp_path: Path, base: str | None) -> None:
        cwd = None if base is None else PathInput(tmp_path / base)

        result = normalize_input_artifacts([ArtifactId("")], cwd=cwd)

        assert result.unwrap_err() == [InvalidProjectPath(path="")]

    def test_dot_identifies_explicit_non_root_base(self, tmp_path: Path) -> None:
        result = normalize_input_artifacts([ArtifactId(".")], cwd=PathInput(tmp_path / "nested"))

        assert result.unwrap() == [ArtifactId("@/nested")]


class TestSelectedRelationIds:
    def test_unknown_relation_filter(self) -> None:
        relation = Relation(id=RelationId("tests"))

        failures = selected_relation_ids({relation.id: relation}, [RelationId("missing")]).unwrap_err()

        assert failures == [errors.UnknownRelationFilter(relation=RelationId("missing"))]


@pytest.mark.usefixtures("project_settings")
class TestQueryFilesetDependencies:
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
        relations = (make_relation_pair(),)
        rules = (make_rule(select("code", identity=variable("P")), select(None, named_for=variable("P"))),)
        validate_relation_rules(catalog, relations, rules).unwrap()

        with workspace_scope(catalog):
            canonical = query_fileset_dependencies(
                FilesetDiscovery(), relations, rules, ArtifactId("@/" + subject)
            ).unwrap()
            reverse = query_fileset_dependencies(
                FilesetDiscovery(), relations, rules, ArtifactId("@/" + test)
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
            source=define(union(exact("@/shared.py"), exact("@/source.py"))),
            target=define(union(exact("@/shared.py"), exact("@/target.py"))),
        )
        relations = make_relation_pair(), make_relation_pair("owns", "owned_by")
        rules = (make_rule(reference("source"), reference("target")),)
        validate_relation_rules(catalog, relations, rules).unwrap()

        with workspace_scope(catalog):
            result = query_fileset_dependencies(
                FilesetDiscovery(),
                relations,
                rules,
                ArtifactId("@/shared.py"),
                relation_ids=relation_ids,
            ).unwrap()

        assert grouped_paths(result) == expected

    def test_all_applicable_rules_contribute_deduplicated_and_ordered_dependencies(self, tmp_path: Path) -> None:
        make_files(tmp_path, "source.py", "deps/z.py", "deps/a.py")
        catalog = make_valid_catalog(
            source=define(exact("@/source.py")),
            all_deps=define(glob("@/deps/*.py")),
            first=define(exact("@/deps/a.py")),
        )
        relations = make_relation_pair(), make_relation_pair("governed_by", "governs")
        rules = (
            make_rule(reference("source"), reference("all_deps")),
            make_rule(reference("source"), reference("first")),
            make_rule(reference("source"), reference("first"), "governed_by"),
        )
        validate_relation_rules(catalog, relations, rules).unwrap()

        with workspace_scope(catalog):
            result = query_fileset_dependencies(
                FilesetDiscovery(), relations, rules, ArtifactId("@/source.py")
            ).unwrap()

        assert result.dependencies == (
            Dependency(
                relation=RelationId("governed_by"), dependency=ArtifactId("@/deps/a.py"), state=FileState.present
            ),
            Dependency(
                relation=RelationId("tested_by"), dependency=ArtifactId("@/deps/a.py"), state=FileState.present
            ),
            Dependency(
                relation=RelationId("tested_by"), dependency=ArtifactId("@/deps/z.py"), state=FileState.present
            ),
        )

    def test_explicit_dependency_keeps_its_identity_when_file_state_changes(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(source=define(exact("@/source.py")), target=define(exact("@/dependency.py")))
        relations = (make_relation_pair(),)
        rules = (make_rule(reference("source"), reference("target")),)
        validate_relation_rules(catalog, relations, rules).unwrap()

        def dependency() -> Dependency:
            with workspace_scope(catalog):
                (match,) = (
                    query_fileset_dependencies(FilesetDiscovery(), relations, rules, ArtifactId("@/source.py"))
                    .unwrap()
                    .dependencies
                )
            return match

        missing = Dependency(
            relation=RelationId("tested_by"), dependency=ArtifactId("@/dependency.py"), state=FileState.missing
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
        relations = (make_relation_pair(),)
        rules = (make_rule(reference("source"), reference("target")),)
        validate_relation_rules(catalog, relations, rules).unwrap()

        with workspace_scope(catalog):
            forward = query_fileset_dependencies(
                FilesetDiscovery(), relations, rules, ArtifactId("@/source.py")
            ).unwrap()
            reverse = query_fileset_dependencies(
                FilesetDiscovery(), relations, rules, ArtifactId("@/deps/future.py")
            ).unwrap()

        missing = Dependency(
            relation=RelationId("tested_by"), dependency=ArtifactId("@/deps/future.py"), state=FileState.missing
        )
        present = Dependency(
            relation=RelationId("tests"), dependency=ArtifactId("@/source.py"), state=FileState.present
        )
        assert forward.dependencies == ((missing,) if includes_missing else ())
        assert reverse.dependencies == ((present,) if includes_missing else ())

    @pytest.mark.parametrize("artifact", ["@/source.py", "@/deps/future.py"], ids=["forward", "reverse"])
    def test_union_reports_ambiguous_missing_path_in_both_directions(self, tmp_path: Path, artifact: str) -> None:
        make_files(tmp_path, "source.py")
        catalog = make_valid_catalog(
            source=define(exact("@/source.py")),
            target=define(union(exact("@/deps/future.py"), glob("@/deps/{*module}.py")), module="{module?}"),
        )
        relations = (make_relation_pair(),)
        rules = (make_rule(reference("source"), reference("target")),)
        validate_relation_rules(catalog, relations, rules).unwrap()

        with workspace_scope(catalog):
            result = query_fileset_dependencies(FilesetDiscovery(), relations, rules, ArtifactId(artifact))

        (failure,) = result.unwrap_err()
        assert isinstance(failure, fileset_errors.AmbiguousSelection)
        assert failure.identity == "@/deps/future.py"
        assert {} in (failure.first, failure.second)
        assert {BindingName("module"): "future"} in (failure.first, failure.second)

    @pytest.mark.parametrize("form", ["absolute", "relative", "root_anchored"])
    def test_normalizes_input_paths_before_matching(self, tmp_path: Path, form: str) -> None:
        make_files(tmp_path, "src/a.py", "target.md")
        catalog = make_valid_catalog(source=define(exact("@/src/a.py")), target=define(exact("@/target.md")))
        relations = (make_relation_pair(),)
        rules = (make_rule(reference("source"), reference("target")),)
        validate_relation_rules(catalog, relations, rules).unwrap()
        artifact = {"absolute": str(tmp_path / "src/a.py"), "relative": "./a.py", "root_anchored": "@/src/./a.py"}[
            form
        ]

        with workspace_scope(catalog):
            result = query_fileset_dependencies(
                FilesetDiscovery(),
                relations,
                rules,
                ArtifactId(artifact),
                cwd=PathInput(tmp_path / "src"),
            ).unwrap()

        assert grouped_paths(result) == {"tested_by": ["@/target.md"]}

    def test_rejects_invalid_input_path(self) -> None:
        assert query_fileset_dependencies(FilesetDiscovery(), (), (), ArtifactId("@/../outside.py")).is_err(
            InvalidProjectPath
        )

    def test_empty_declarations_return_no_dependencies(self) -> None:
        result = query_fileset_dependencies(FilesetDiscovery(), (), (), ArtifactId("@/a.py")).unwrap()

        assert result.dependencies == ()

    def test_reports_first_unknown_filter_before_path_normalization(self) -> None:
        result = query_fileset_dependencies(
            FilesetDiscovery(),
            (make_relation_pair(),),
            (),
            ArtifactId("@/../outside.py"),
            relation_ids={RelationId("tests"), RelationId("zeta"), RelationId("absent")},
        )

        assert result.unwrap_err() == [errors.UnknownRelationFilter(relation="absent")]

    def test_does_not_evaluate_unselected_relation_rules(self, tmp_path: Path) -> None:
        make_files(tmp_path, "source.py", "target.py")
        (tmp_path / "linked").symlink_to(tmp_path)
        catalog = make_valid_catalog(
            source=define(exact("@/source.py")),
            target=define(exact("@/target.py")),
            invalid=define(glob("@/linked/*.py")),
        )
        relations = make_relation_pair(), make_relation_pair("governed_by", "governs")
        rules = (
            make_rule(reference("source"), reference("invalid"), "governed_by"),
            make_rule(reference("source"), reference("target")),
        )
        validate_relation_rules(catalog, relations, rules).unwrap()

        with workspace_scope(catalog):
            result = query_fileset_dependencies(
                FilesetDiscovery(),
                relations,
                rules,
                ArtifactId("@/source.py"),
                relation_ids={RelationId("tested_by")},
            ).unwrap()

        assert grouped_paths(result) == {"tested_by": ["@/target.py"]}

    def test_reports_failed_rule_and_endpoint_without_partial_results(self, tmp_path: Path) -> None:
        make_files(tmp_path, "source.py", "doc.md", "ambiguous.md")
        catalog = make_valid_catalog(
            source=define(exact("@/source.py"), module="library"),
            valid=define(exact("@/doc.md")),
            first=define(exact("@/ambiguous.md"), topic="library"),
            second=define(exact("@/ambiguous.md"), topic="storage"),
        )
        relations = (make_relation_pair(),)
        rules = (
            make_rule(reference("source"), reference("valid")),
            make_rule(
                select("source", module=variable("M")),
                union(select("first", topic=variable("M")), select("second", topic=variable("M"))),
            ),
        )
        validate_relation_rules(catalog, relations, rules).unwrap()

        with workspace_scope(catalog):
            result = query_fileset_dependencies(FilesetDiscovery(), relations, rules, ArtifactId("@/source.py"))
        (failure,) = result.unwrap_err()

        assert isinstance(failure, fileset_errors.AmbiguousSelection)
        assert failure.identity == "@/ambiguous.md"
        assert failure.scope == ("rule 2 (`tested_by`)", "target", "rule selection", "union")
        assert {failure.first[BindingName("M")], failure.second[BindingName("M")]} == {"library", "storage"}

    def test_subsequent_queries_reflect_filesystem_mutations(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(source=define(exact("@/source.py")), target=define(glob("@/docs/*.md")))
        relations = (make_relation_pair(),)
        rules = (make_rule(reference("source"), reference("target")),)
        validate_relation_rules(catalog, relations, rules).unwrap()

        def query() -> dict[RelationId, list[ArtifactId]]:
            with workspace_scope(catalog):
                result = query_fileset_dependencies(
                    FilesetDiscovery(), relations, rules, ArtifactId("@/source.py")
                ).unwrap()
            return grouped_paths(result)

        assert query() == {}

        make_files(tmp_path, "docs/first.md")
        assert query() == {"tested_by": ["@/docs/first.md"]}

        (tmp_path / "docs/first.md").rename(tmp_path / "docs/renamed.md")
        assert query() == {"tested_by": ["@/docs/renamed.md"]}

        (tmp_path / "docs/renamed.md").unlink()
        assert query() == {}
