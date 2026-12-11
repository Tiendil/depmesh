from __future__ import annotations

from pathlib import Path

import pytest
from llm_tool_cli.output.tests.helpers import warning_messages
from llm_tool_cli.paths import PathInput, ProjectRootPath, resolve_project_root
from llm_tool_cli.paths.errors import InvalidProjectPath
from pytest_mock import MockerFixture

from depmesh.discovery import errors, query_fileset_dependencies, validate_relation_rules
from depmesh.discovery.entities import DependencyRule, DependencyRuleConfig, compile_dependency_rule
from depmesh.discovery.query import normalize_input_artifacts, query_dependencies, selected_relation_ids
from depmesh.discovery.tests.make import make_relation_pair, make_rule
from depmesh.domain.entities import ArtifactId, Dependency, Relation, RelationId
from depmesh.filesets import errors as fileset_errors
from depmesh.filesets.entities import BindingName
from depmesh.filesets.tests.make import (
    define,
    difference,
    exact,
    glob,
    make_files,
    make_valid_catalog,
    reference,
    select,
    union,
    variable,
)


def touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")


def project_root(path: Path) -> ProjectRootPath:
    return resolve_project_root(PathInput(path)).unwrap()


def make_relation(relation_id: str) -> Relation:
    return Relation(id=RelationId(relation_id))


def make_relation_index(*relations: Relation) -> dict[RelationId, Relation]:
    return {relation.id: relation for relation in relations}


def make_relation_ids(*relations: Relation) -> set[RelationId]:
    return set(make_relation_index(*relations))


def make_rules(*raw_rules: dict[str, object]) -> tuple[DependencyRule, ...]:
    return tuple(compile_dependency_rule(DependencyRuleConfig.model_validate(rule)) for rule in raw_rules)


class TestNormalizeInputArtifacts:
    @pytest.mark.parametrize("base", [None, "nested"])
    def test_rejects_empty_path_with_shared_diagnostic(self, tmp_path: Path, base: str | None) -> None:
        cwd = None if base is None else PathInput(tmp_path / base)

        result = normalize_input_artifacts(project_root(tmp_path), [ArtifactId("")], cwd=cwd)

        assert result.unwrap_err() == [InvalidProjectPath(path="")]

    def test_dot_identifies_explicit_non_root_base(self, tmp_path: Path) -> None:
        result = normalize_input_artifacts(
            project_root(tmp_path), [ArtifactId(".")], cwd=PathInput(tmp_path / "nested")
        )

        assert result.unwrap() == [ArtifactId("@/nested")]


class TestQueryDependencies:
    @pytest.mark.parametrize(
        ("source", "template"),
        [
            ({"type": "files", "pattern": "@/{package}/file.py"}, "@/{package}/file.py"),
            ({"type": "list", "artifacts": ["@/{package}/file.py"]}, "@/{package}/file.py"),
            ({"type": "command", "command": "printf '@/file_{package}.py'"}, "printf '@/file_{package}.py'"),
            (
                {
                    "type": "filter",
                    "source": {"type": "list", "artifacts": ["@/file.py"]},
                    "predicate": {"type": "one_of", "artifacts": ["@/{package}/file.py"]},
                },
                "@/{package}/file.py",
            ),
            (
                {
                    "type": "filter",
                    "source": {"type": "list", "artifacts": ["@/file.py"]},
                    "predicate": {"type": "glob", "pattern": "@/{package}/file.py"},
                },
                "@/{package}/file.py",
            ),
            (
                {
                    "type": "filter",
                    "source": {"type": "list", "artifacts": ["@/file.py"]},
                    "predicate": {"type": "regex", "pattern": "^@/{package}"},
                },
                "^@/{package}",
            ),
        ],
    )
    def test_propagates_empty_required_capture(
        self, tmp_path: Path, mocker: MockerFixture, source: dict[str, object], template: str
    ) -> None:
        execute = mocker.patch("depmesh.discovery.sources.command.subprocess.run")
        relations = (make_relation("tests"),)
        rules = make_rules(
            {
                "relation": "tests",
                "input": {"type": "glob", "pattern": "@/src/{**package}/{*module}.py"},
                "output": source,
            }
        )

        result = query_dependencies(
            project_root(tmp_path),
            make_relation_index(*relations),
            rules,
            ArtifactId("@/src/api.py"),
            relation_ids=make_relation_ids(*relations),
        )

        assert result.unwrap_err() == [errors.EmptyRequiredCapture(capture="package", template=template)]
        assert warning_messages() == []
        execute.assert_not_called()

    @pytest.mark.parametrize("failure_in_predicate", [True, False])
    def test_propagates_rule_failure(self, tmp_path: Path, failure_in_predicate: bool) -> None:
        relations = (make_relation("tests"),)
        rules = make_rules(
            {
                "relation": "tests",
                "input": {"type": "one_of", "artifacts": ["../outside.py" if failure_in_predicate else "@/src/a.py"]},
                "output": {"type": "list", "artifacts": ["@/a.py" if failure_in_predicate else "../outside.py"]},
            }
        )

        result = query_dependencies(
            project_root(tmp_path),
            make_relation_index(*relations),
            rules,
            ArtifactId("@/src/a.py"),
            relation_ids=make_relation_ids(*relations),
        )

        assert result.unwrap_err() == [InvalidProjectPath(path=str(tmp_path / "../outside.py"))]

    def test_deduplicates_and_orders_dependencies_from_one_artifact(self, tmp_path: Path) -> None:
        touch(tmp_path / "src/a.py")
        touch(tmp_path / "tests/test_a.py")
        touch(tmp_path / "tests/test_b.py")
        relations = (make_relation("tests"),)
        rules = make_rules(
            {
                "relation": "tests",
                "input": {"type": "glob", "pattern": "@/src/{*module}.py"},
                "output": {
                    "type": "union",
                    "items": [
                        {"type": "list", "artifacts": ["@/tests/test_{module}.py"]},
                        {"type": "files", "pattern": "@/tests/test_*.py"},
                    ],
                },
            }
        )

        result = query_dependencies(
            project_root(tmp_path),
            make_relation_index(*relations),
            rules,
            ArtifactId("@/src/a.py"),
            relation_ids=make_relation_ids(*relations),
            cwd=PathInput(tmp_path),
        ).unwrap()

        assert result.grouped() == {"tests": ["@/tests/test_a.py", "@/tests/test_b.py"]}

    def test_uses_filter_source_with_regex_predicate(self, tmp_path: Path) -> None:
        touch(tmp_path / "src/a.py")
        touch(tmp_path / "specs/a.md")
        touch(tmp_path / "specs/b.md")
        relations = (make_relation("specs"),)
        rules = make_rules(
            {
                "relation": "specs",
                "input": {"type": "regex", "pattern": r"^@/src/(?P<module>[a-z]+)\.py$"},
                "output": {
                    "type": "filter",
                    "source": {"type": "files", "pattern": "@/specs/*.md"},
                    "predicate": {"type": "regex", "pattern": r"^@/specs/{module}\.md$"},
                },
            }
        )

        result = query_dependencies(
            project_root(tmp_path),
            make_relation_index(*relations),
            rules,
            ArtifactId("@/src/a.py"),
            relation_ids=make_relation_ids(*relations),
            cwd=PathInput(tmp_path),
        ).unwrap()

        assert result.grouped() == {"specs": ["@/specs/a.md"]}

    def test_uses_command_source(self, tmp_path: Path) -> None:
        touch(tmp_path / "src/a.py")
        touch(tmp_path / "tests/test_a.py")
        relations = (make_relation("tests"),)
        rules = make_rules(
            {
                "relation": "tests",
                "input": {"type": "glob", "pattern": "@/src/{*module}.py"},
                "output": {"type": "command", "command": "printf '@/tests/test_{module}.py\\n'"},
            }
        )

        result = query_dependencies(
            project_root(tmp_path),
            make_relation_index(*relations),
            rules,
            ArtifactId("@/src/a.py"),
            relation_ids=make_relation_ids(*relations),
            cwd=PathInput(tmp_path),
        ).unwrap()

        assert result.grouped() == {"tests": ["@/tests/test_a.py"]}

    def test_files_source_missing_file_returns_empty_result(self, tmp_path: Path) -> None:
        touch(tmp_path / "src/a.py")
        relations = (make_relation("tests"),)
        rules = make_rules(
            {
                "relation": "tests",
                "input": {"type": "glob", "pattern": "@/src/{**package}/{*module}.py"},
                "output": {"type": "files", "pattern": "@/tests/{package?}/test_{module}.py"},
            }
        )

        result = query_dependencies(
            project_root(tmp_path),
            make_relation_index(*relations),
            rules,
            ArtifactId("@/src/a.py"),
            relation_ids=make_relation_ids(*relations),
            cwd=PathInput(tmp_path),
        ).unwrap()

        assert result.grouped() == {}
        assert warning_messages() == []

    @pytest.mark.parametrize("package_path", ["", "core/nested"])
    def test_maps_modules_and_tests_with_optional_package_path(self, tmp_path: Path, package_path: str) -> None:
        package = Path("src") / package_path
        module = (package / "__init__.py").as_posix()
        test = (package / "tests/test___init__.py").as_posix()
        touch(tmp_path / module)
        touch(tmp_path / test)
        relations = (make_relation("tested_by"), make_relation("tests"))
        rules = make_rules(
            {
                "relation": "tested_by",
                "input": {
                    "type": "all",
                    "items": [
                        {"type": "glob", "pattern": "@/src/{**package}/{*module}.py"},
                        {"type": "not", "item": {"type": "glob", "pattern": "@/src/**/tests/**/*.py"}},
                    ],
                },
                "output": {"type": "files", "pattern": "@/src/{package?}/tests/test_{module}.py"},
            },
            {
                "relation": "tests",
                "input": {"type": "glob", "pattern": "@/src/{**package}/tests/test_{*module}.py"},
                "output": {"type": "files", "pattern": "@/src/{package?}/{module}.py"},
            },
        )

        for artifact, expected in [(module, {"tested_by": ["@/" + test]}), (test, {"tests": ["@/" + module]})]:
            result = query_dependencies(
                project_root(tmp_path),
                make_relation_index(*relations),
                rules,
                ArtifactId("@/" + artifact),
                relation_ids=make_relation_ids(*relations),
            ).unwrap()

            assert result.grouped() == expected
        assert warning_messages() == []

    def test_relation_filter_uses_explicit_relation_id(self, tmp_path: Path) -> None:
        touch(tmp_path / "src/a.py")
        touch(tmp_path / "tests/test_a.py")
        touch(tmp_path / "specs/a.md")
        relations = (make_relation("tests"), make_relation("specs"))
        rules = make_rules(
            {
                "relation": "tests",
                "input": {"type": "glob", "pattern": "@/src/{*module}.py"},
                "output": {"type": "list", "artifacts": ["@/tests/test_{module}.py"]},
            },
            {
                "relation": "specs",
                "input": {"type": "glob", "pattern": "@/src/{*module}.py"},
                "output": {"type": "list", "artifacts": ["@/specs/{module}.md"]},
            },
        )

        result = query_dependencies(
            project_root(tmp_path),
            make_relation_index(*relations),
            rules,
            ArtifactId("@/src/a.py"),
            relation_ids={RelationId("tests")},
            cwd=PathInput(tmp_path),
        ).unwrap()

        assert result.grouped() == {"tests": ["@/tests/test_a.py"]}

    def test_all_selected_relations_can_contribute_for_one_artifact(self, tmp_path: Path) -> None:
        touch(tmp_path / "src/a.py")
        touch(tmp_path / "tests/test_a.py")
        touch(tmp_path / "specs/a.md")
        relations = (make_relation("tests"), make_relation("specs"))
        rules = make_rules(
            {
                "relation": "tests",
                "input": {"type": "glob", "pattern": "@/src/{*module}.py"},
                "output": {"type": "list", "artifacts": ["@/tests/test_{module}.py"]},
            },
            {
                "relation": "specs",
                "input": {"type": "glob", "pattern": "@/src/{*module}.py"},
                "output": {"type": "list", "artifacts": ["@/specs/{module}.md"]},
            },
        )

        result = query_dependencies(
            project_root(tmp_path),
            make_relation_index(*relations),
            rules,
            ArtifactId("@/src/a.py"),
            relation_ids=make_relation_ids(*relations),
            cwd=PathInput(tmp_path),
        ).unwrap()

        assert result.grouped() == {
            "specs": ["@/specs/a.md"],
            "tests": ["@/tests/test_a.py"],
        }

    def test_reverse_lookup_requires_explicit_relation_and_rule(self, tmp_path: Path) -> None:
        touch(tmp_path / "src/a.py")
        touch(tmp_path / "tests/test_a.py")
        relations = (make_relation("tested_by"),)
        rules = make_rules(
            {
                "relation": "tested_by",
                "input": {"type": "glob", "pattern": "@/tests/test_{*module}.py"},
                "output": {"type": "list", "artifacts": ["@/src/{module}.py"]},
            }
        )

        result = query_dependencies(
            project_root(tmp_path),
            make_relation_index(*relations),
            rules,
            ArtifactId("@/tests/test_a.py"),
            relation_ids={RelationId("tested_by")},
            cwd=PathInput(tmp_path),
        ).unwrap()

        assert result.grouped() == {"tested_by": ["@/src/a.py"]}

    def test_skips_rule_with_missing_relation(self, tmp_path: Path) -> None:
        touch(tmp_path / "src/a.py")
        touch(tmp_path / "tests/test_a.py")
        rules = make_rules(
            {
                "relation": "tests",
                "input": {"type": "glob", "pattern": "@/src/{*module}.py"},
                "output": {"type": "list", "artifacts": ["@/tests/test_{module}.py"]},
            }
        )

        result = query_dependencies(
            project_root(tmp_path),
            {},
            rules,
            ArtifactId("@/src/a.py"),
            relation_ids={RelationId("tests")},
            cwd=PathInput(tmp_path),
        ).unwrap()

        assert result.grouped() == {}

    def test_unknown_relation_filter(self, tmp_path: Path) -> None:
        relations = (make_relation("tests"),)

        failures = selected_relation_ids(make_relation_index(*relations), [RelationId("missing")]).unwrap_err()
        assert failures == [errors.UnknownRelationFilter(relation=RelationId("missing"))]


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

        canonical = query_fileset_dependencies(
            project_root(tmp_path), catalog, relations, rules, ArtifactId("@/" + subject)
        ).unwrap()
        reverse = query_fileset_dependencies(
            project_root(tmp_path), catalog, relations, rules, ArtifactId("@/" + test)
        ).unwrap()

        assert canonical.grouped() == {"tested_by": ["@/" + test]}
        assert reverse.grouped() == {"tests": ["@/" + subject]}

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

        result = query_fileset_dependencies(
            project_root(tmp_path), catalog, relations, rules, ArtifactId("@/shared.py"), relation_ids=relation_ids
        ).unwrap()

        assert result.grouped() == expected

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

        result = query_fileset_dependencies(
            project_root(tmp_path), catalog, relations, rules, ArtifactId("@/source.py")
        ).unwrap()

        assert result.dependencies == (
            Dependency(relation=RelationId("governed_by"), dependency=ArtifactId("@/deps/a.py")),
            Dependency(relation=RelationId("tested_by"), dependency=ArtifactId("@/deps/a.py")),
            Dependency(relation=RelationId("tested_by"), dependency=ArtifactId("@/deps/z.py")),
        )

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

        result = query_fileset_dependencies(
            project_root(tmp_path), catalog, relations, rules, ArtifactId(artifact), cwd=PathInput(tmp_path / "src")
        ).unwrap()

        assert result.grouped() == {"tested_by": ["@/target.md"]}

    def test_rejects_invalid_input_path(self, tmp_path: Path) -> None:
        assert query_fileset_dependencies(
            project_root(tmp_path), make_valid_catalog(), (), (), ArtifactId("@/../outside.py")
        ).is_err(InvalidProjectPath)

    def test_empty_declarations_return_no_dependencies(self, tmp_path: Path) -> None:
        result = query_fileset_dependencies(
            project_root(tmp_path), make_valid_catalog(), (), (), ArtifactId("@/a.py")
        ).unwrap()

        assert result.dependencies == ()

    def test_reports_first_unknown_filter_before_path_normalization(self, tmp_path: Path) -> None:
        result = query_fileset_dependencies(
            project_root(tmp_path),
            make_valid_catalog(),
            (make_relation_pair(),),
            (),
            ArtifactId("@/../outside.py"),
            relation_ids={RelationId("tests"), RelationId("zeta"), RelationId("absent")},
        )

        assert result.unwrap_err() == [errors.UnknownRelationFilter(relation="absent")]

    def test_does_not_evaluate_unselected_relation_rules(self, tmp_path: Path) -> None:
        make_files(tmp_path, "source.py", "target.py")
        catalog = make_valid_catalog(
            source=define(exact("@/source.py")),
            target=define(exact("@/target.py")),
            invalid=define(glob("@/../*.py")),
        )
        relations = make_relation_pair(), make_relation_pair("governed_by", "governs")
        rules = (
            make_rule(reference("source"), reference("invalid"), "governed_by"),
            make_rule(reference("source"), reference("target")),
        )
        validate_relation_rules(catalog, relations, rules).unwrap()

        result = query_fileset_dependencies(
            project_root(tmp_path),
            catalog,
            relations,
            rules,
            ArtifactId("@/source.py"),
            relation_ids={RelationId("tested_by")},
        ).unwrap()

        assert result.grouped() == {"tested_by": ["@/target.py"]}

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

        result = query_fileset_dependencies(
            project_root(tmp_path), catalog, relations, rules, ArtifactId("@/source.py")
        )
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
            return (
                query_fileset_dependencies(
                    project_root(tmp_path), catalog, relations, rules, ArtifactId("@/source.py")
                )
                .unwrap()
                .grouped()
            )

        assert query() == {}

        make_files(tmp_path, "docs/first.md")
        assert query() == {"tested_by": ["@/docs/first.md"]}

        (tmp_path / "docs/first.md").rename(tmp_path / "docs/renamed.md")
        assert query() == {"tested_by": ["@/docs/renamed.md"]}

        (tmp_path / "docs/renamed.md").unlink()
        assert query() == {}
