from __future__ import annotations

from pathlib import Path

import pytest
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.discovery import errors, validate_relation_rules
from depmesh.discovery.rules import evaluate_rule, validate_rule
from depmesh.discovery.tests.make import make_relation_pair, make_rule
from depmesh.domain.entities import RelationId
from depmesh.filesets import FilesetCatalog, FilesetDiscovery
from depmesh.filesets import errors as fileset_errors
from depmesh.filesets.entities import BindingName, FilesetName, PropertyName
from depmesh.filesets.tests.make import (
    define,
    exact,
    glob,
    make_files,
    make_valid_catalog,
    reference,
    select,
    union,
    variable,
    workspace_scope,
)


@pytest.fixture
def binding_catalog() -> FilesetCatalog:
    return make_valid_catalog(
        source=define(glob("@/src/{*module}/{*kind}.py"), module="ffun.{module}", kind="{kind}"),
        target=define(glob("@/specs/{*topic}/**/{*role}.md"), topic="ffun.{topic}", role="{role}"),
    )


class TestValidateRule:
    def test_accepts_endpoints_without_bindings(self, binding_catalog: FilesetCatalog) -> None:
        rule = make_rule(reference("source"), reference("target"))

        assert validate_rule(binding_catalog, rule).unwrap() is None

    def test_accepts_equal_binding_names_with_different_properties(self, binding_catalog: FilesetCatalog) -> None:
        rule = make_rule(
            select("source", module=variable("M"), kind=variable("K", optional=True)),
            select("target", role=variable("K"), topic=variable("M", optional=True)),
        )

        assert validate_rule(binding_catalog, rule).unwrap() is None

    def test_reports_all_unshared_binding_names_in_order(self, binding_catalog: FilesetCatalog) -> None:
        rule = make_rule(
            select("source", module=variable("Z"), kind=variable("A")),
            select("target", topic=variable("Y")),
        )

        assert validate_rule(binding_catalog, rule).unwrap_err() == [
            errors.RuleBindingsMismatch(
                source_only=(BindingName("A"), BindingName("Z")), target_only=(BindingName("Y"),)
            )
        ]

    @pytest.mark.parametrize("source_has_binding", [False, True])
    def test_requires_binding_on_both_endpoints(
        self, binding_catalog: FilesetCatalog, source_has_binding: bool
    ) -> None:
        source = select("source", module=variable("M", optional=True)) if source_has_binding else reference("source")
        target = reference("target") if source_has_binding else select("target", topic=variable("M"))
        rule = make_rule(source, target)

        assert validate_rule(binding_catalog, rule).unwrap_err() == [
            errors.RuleBindingsMismatch(
                source_only=(BindingName("M"),) if source_has_binding else (),
                target_only=() if source_has_binding else (BindingName("M"),),
            )
        ]

    @pytest.mark.parametrize("endpoint", ["source", "target"])
    def test_rejects_globs_in_either_endpoint(self, binding_catalog: FilesetCatalog, endpoint: str) -> None:
        invalid_selection = glob("@/*.py")
        source = union(reference("source"), invalid_selection) if endpoint == "source" else reference("source")
        target = union(reference("target"), invalid_selection) if endpoint == "target" else reference("target")

        (failure,) = validate_rule(binding_catalog, make_rule(source, target)).unwrap_err()

        assert isinstance(failure, fileset_errors.InvalidSelection)
        assert failure.scope == (endpoint, "rule selection")

    def test_reports_source_error_before_target_error(self, binding_catalog: FilesetCatalog) -> None:
        rule = make_rule(reference("absent"), select("target", unknown=variable("M")))

        assert validate_rule(binding_catalog, rule).unwrap_err() == [
            fileset_errors.UnknownFileset(scope=("source", "rule selection"), fileset=FilesetName("absent")),
        ]

    def test_reports_target_error_before_binding_mismatch(self, binding_catalog: FilesetCatalog) -> None:
        rule = make_rule(select("source", module=variable("M")), select("target", unknown=variable("T")))

        assert validate_rule(binding_catalog, rule).unwrap_err() == [
            fileset_errors.UnknownProperty(scope=("target", "rule selection"), property_name=PropertyName("unknown")),
        ]

    @pytest.mark.parametrize("endpoint", ["source", "target"])
    def test_requires_binding_in_every_alternative(self, binding_catalog: FilesetCatalog, endpoint: str) -> None:
        source_binding = select("source", module=variable("M", optional=True))
        target_binding = select("target", topic=variable("M", optional=True))
        source = union(source_binding, reference("source")) if endpoint == "source" else source_binding
        target = union(target_binding, reference("target")) if endpoint == "target" else target_binding

        assert validate_rule(binding_catalog, make_rule(source, target)).unwrap_err() == [
            fileset_errors.UnguaranteedSelectionBindings(
                scope=(endpoint, "rule selection"), bindings=(BindingName("M"),)
            )
        ]


class TestValidateRelationRules:
    def test_accepts_empty_declarations(self) -> None:
        assert validate_relation_rules(make_valid_catalog(), (), ()).unwrap() is None

    def test_accepts_declared_relation_without_rules(self) -> None:
        assert validate_relation_rules(make_valid_catalog(), (make_relation_pair(),), ()).unwrap() is None

    def test_accepts_multiple_rules_referencing_one_canonical_relation(self, binding_catalog: FilesetCatalog) -> None:
        rules = (
            make_rule(reference("source"), reference("target")),
            make_rule(select("source", module=variable("M")), select("target", topic=variable("M"))),
        )

        assert validate_relation_rules(binding_catalog, (make_relation_pair(),), rules).unwrap() is None

    @pytest.mark.parametrize(
        ("canonical", "reverse", "duplicate"),
        [
            ("tested_by", "other", "tested_by"),
            ("tests", "other", "tests"),
            ("other", "tested_by", "tested_by"),
            ("other", "tests", "tests"),
        ],
    )
    def test_rejects_duplicate_direction_ids(self, canonical: str, reverse: str, duplicate: str) -> None:
        relations = (make_relation_pair(), make_relation_pair(canonical, reverse))

        assert validate_relation_rules(make_valid_catalog(), relations, ()).unwrap_err() == [
            errors.DuplicateRelationId(scope=(f"relation `{canonical}`",), relation=RelationId(duplicate)),
        ]

    def test_reports_first_duplicate_id_before_invalid_rules(self, binding_catalog: FilesetCatalog) -> None:
        relations = (make_relation_pair(), make_relation_pair("tests", "tested_by"))
        rules = (make_rule(reference("source"), reference("target"), "absent"),)

        assert validate_relation_rules(binding_catalog, relations, rules).unwrap_err() == [
            errors.DuplicateRelationId(scope=("relation `tests`",), relation=RelationId("tests")),
        ]

    @pytest.mark.parametrize("relation_id", ["absent", "tests"])
    def test_requires_declared_canonical_id(self, binding_catalog: FilesetCatalog, relation_id: str) -> None:
        rule = make_rule(reference("source"), reference("target"), relation_id)

        (failure,) = validate_relation_rules(binding_catalog, (make_relation_pair(),), (rule,)).unwrap_err()

        assert isinstance(failure, errors.UnknownRuleRelation)
        assert failure.relation == relation_id
        assert failure.scope == (f"rule 1 (`{relation_id}`)",)

    def test_reports_unknown_relation_before_invalid_endpoint(self, binding_catalog: FilesetCatalog) -> None:
        rules = (make_rule(reference("absent_source"), reference("target"), "absent"),)

        assert validate_relation_rules(binding_catalog, (make_relation_pair(),), rules).unwrap_err() == [
            errors.UnknownRuleRelation(scope=("rule 1 (`absent`)",), relation=RelationId("absent")),
        ]

    def test_reports_first_invalid_rule_in_declaration_order(self, binding_catalog: FilesetCatalog) -> None:
        rules = (
            make_rule(reference("absent_source"), reference("target")),
            make_rule(reference("source"), reference("target"), "absent"),
        )

        assert validate_relation_rules(binding_catalog, (make_relation_pair(),), rules).unwrap_err() == [
            fileset_errors.UnknownFileset(
                scope=("rule 1 (`tested_by`)", "source", "rule selection"),
                fileset=FilesetName("absent_source"),
            ),
        ]

    def test_reports_affected_rule_for_binding_mismatch(self, binding_catalog: FilesetCatalog) -> None:
        rules = (
            make_rule(reference("source"), reference("target")),
            make_rule(select("source", module=variable("M")), reference("target")),
        )

        assert validate_relation_rules(binding_catalog, (make_relation_pair(),), rules).unwrap_err() == [
            errors.RuleBindingsMismatch(
                scope=("rule 2 (`tested_by`)",), source_only=(BindingName("M"),), target_only=()
            ),
        ]


@pytest.mark.usefixtures("project_settings")
class TestEvaluateRule:
    @pytest.mark.parametrize(
        ("identity", "reverse", "expected"),
        [
            ("@/src/a.py", False, ("@/specs/a.md", "@/specs/z.md")),
            ("@/specs/z.md", True, ("@/src/a.py", "@/src/b.py")),
        ],
    )
    def test_discovers_cartesian_product_without_bindings(
        self, tmp_path: Path, identity: str, reverse: bool, expected: tuple[str, ...]
    ) -> None:
        make_files(tmp_path, "src/b.py", "src/a.py", "specs/z.md", "specs/a.md", "unrelated.py")
        catalog = make_valid_catalog(source=define(glob("@/src/*.py")), target=define(glob("@/specs/*.md")))
        rule = make_rule(reference("source"), reference("target"))
        validate_rule(catalog, rule).unwrap()

        with workspace_scope(catalog):
            result = evaluate_rule(FilesetDiscovery(), rule, ProjectPathId(identity), reverse=reverse)

        assert result.unwrap() == expected

    def test_requires_equality_of_all_shared_bindings(self, tmp_path: Path, binding_catalog: FilesetCatalog) -> None:
        make_files(
            tmp_path,
            "src/library/code.py",
            "specs/library/code.md",
            "specs/library/nested/code.md",
            "specs/library/test.md",
            "specs/storage/code.md",
        )
        rule = make_rule(
            select("source", module=variable("M"), kind=variable("K")),
            select("target", role=variable("K"), topic=variable("M")),
        )
        validate_rule(binding_catalog, rule).unwrap()

        with workspace_scope(binding_catalog):
            assert evaluate_rule(FilesetDiscovery(), rule, ProjectPathId("@/src/library/code.py")).unwrap() == (
                "@/specs/library/code.md",
                "@/specs/library/nested/code.md",
            )

    @pytest.mark.parametrize(
        ("optional_endpoints", "identity", "reverse", "expected"),
        [
            ((True, True), "@/src/root.py", False, ("@/specs/root.md",)),
            ((True, True), "@/specs/root.md", True, ("@/src/root.py",)),
            ((True, True), "@/src/library/file.py", False, ("@/specs/library/doc.md",)),
            ((True, False), "@/src/root.py", False, ()),
            ((False, True), "@/src/root.py", False, ()),
        ],
    )
    def test_optional_bindings_match_missing_only_to_missing(
        self,
        tmp_path: Path,
        optional_endpoints: tuple[bool, bool],
        identity: str,
        reverse: bool,
        expected: tuple[str, ...],
    ) -> None:
        source_optional, target_optional = optional_endpoints
        make_files(tmp_path, "src/root.py", "src/library/file.py", "specs/root.md", "specs/library/doc.md")
        catalog = make_valid_catalog(
            source=define(union(exact("@/src/root.py"), glob("@/src/{*module}/file.py")), module="{module?}"),
            target=define(union(exact("@/specs/root.md"), glob("@/specs/{*topic}/doc.md")), topic="{topic?}"),
        )
        rule = make_rule(
            select("source", module=variable("M", optional=source_optional)),
            select("target", topic=variable("M", optional=target_optional)),
        )
        validate_rule(catalog, rule).unwrap()

        with workspace_scope(catalog):
            result = evaluate_rule(FilesetDiscovery(), rule, ProjectPathId(identity), reverse=reverse)

        assert result.unwrap() == expected

    @pytest.mark.parametrize(("identity", "reverse"), [("@/src.py", False), ("@/doc.md", True)])
    def test_rejects_ambiguity_even_if_other_endpoint_could_choose_binding(
        self, tmp_path: Path, identity: str, reverse: bool
    ) -> None:
        make_files(tmp_path, "src.py", "doc.md")
        catalog = make_valid_catalog(
            first=define(exact("@/src.py"), module="library"),
            second=define(exact("@/src.py"), module="storage"),
            target=define(exact("@/doc.md"), topic="library"),
        )
        rule = make_rule(
            union(select("first", module=variable("M")), select("second", module=variable("M"))),
            select("target", topic=variable("M")),
        )
        validate_rule(catalog, rule).unwrap()

        with workspace_scope(catalog):
            result = evaluate_rule(FilesetDiscovery(), rule, ProjectPathId(identity), reverse=reverse)
        (failure,) = result.unwrap_err()

        assert isinstance(failure, fileset_errors.AmbiguousSelection)
        assert failure.identity == "@/src.py"
        assert failure.scope == ("source", "rule selection", "union")
        assert {failure.first[BindingName("M")], failure.second[BindingName("M")]} == {"library", "storage"}

    def test_nonmatching_input_does_not_enumerate_opposite_endpoint(self, tmp_path: Path) -> None:
        (tmp_path / "linked").symlink_to(tmp_path)
        catalog = make_valid_catalog(source=define(exact("@/a.py")), target=define(glob("@/linked/*.py")))
        rule = make_rule(reference("source"), reference("target"))
        validate_rule(catalog, rule).unwrap()

        with workspace_scope(catalog):
            assert evaluate_rule(FilesetDiscovery(), rule, ProjectPathId("@/other.py")).unwrap() == ()

    def test_prospective_input_returns_present_and_explicit_missing_paths(self, tmp_path: Path) -> None:
        make_files(tmp_path, "existing.md")
        catalog = make_valid_catalog(
            source=define(exact("@/future.py")),
            target=define(union(glob("@/*.md"), exact("@/future.md"))),
        )
        rule = make_rule(reference("source"), reference("target"))
        validate_rule(catalog, rule).unwrap()

        with workspace_scope(catalog):
            assert evaluate_rule(FilesetDiscovery(), rule, ProjectPathId("@/future.py")).unwrap() == (
                "@/existing.md",
                "@/future.md",
            )

    def test_existing_directory_is_ineligible_as_input(self, tmp_path: Path) -> None:
        make_files(tmp_path, "doc.md")
        (tmp_path / "directory.py").mkdir()
        catalog = make_valid_catalog(source=define(glob("@/*.py")), target=define(exact("@/doc.md")))
        rule = make_rule(reference("source"), reference("target"))
        validate_rule(catalog, rule).unwrap()

        with workspace_scope(catalog):
            assert evaluate_rule(FilesetDiscovery(), rule, ProjectPathId("@/directory.py")).unwrap() == ()

    def test_existing_directory_is_ineligible_as_dependency(self, tmp_path: Path) -> None:
        make_files(tmp_path, "source.py", "regular.md")
        (tmp_path / "directory.md").mkdir()
        catalog = make_valid_catalog(
            source=define(exact("@/source.py")),
            target=define(union(exact("@/directory.md"), exact("@/regular.md"))),
        )
        rule = make_rule(reference("source"), reference("target"))
        validate_rule(catalog, rule).unwrap()

        with workspace_scope(catalog):
            assert evaluate_rule(FilesetDiscovery(), rule, ProjectPathId("@/source.py")).unwrap() == ("@/regular.md",)

    @pytest.mark.parametrize("endpoint", ["source", "target"])
    def test_path_failures_are_not_missing_files(self, tmp_path: Path, endpoint: str) -> None:
        (tmp_path / f"{endpoint}.py").symlink_to(tmp_path / "absent.py")
        catalog = make_valid_catalog(source=define(exact("@/source.py")), target=define(exact("@/target.py")))
        rule = make_rule(reference("source"), reference("target"))
        validate_rule(catalog, rule).unwrap()

        with workspace_scope(catalog):
            (failure,) = evaluate_rule(FilesetDiscovery(), rule, ProjectPathId("@/source.py")).unwrap_err()

        assert isinstance(failure, InvalidProjectPath)
        assert failure.scope[:2] == (endpoint, "rule selection")
