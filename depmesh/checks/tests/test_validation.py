from __future__ import annotations

from depmesh.checks import errors
from depmesh.checks.entities import (
    CheckDefinition,
    CheckMode,
    CheckName,
    FileSelectorName,
    ModeName,
    PairSelectionPolicy,
)
from depmesh.checks.validation import validate_checks
from depmesh.domain.entities import RelationId


class TestValidateChecks:
    def test_accepts_empty_declarations(self) -> None:
        assert validate_checks({}, set(), {}).unwrap() is None

    def test_accepts_multiple_checks_for_one_direction(self) -> None:
        relation = RelationId("governed_by")
        checks = {
            CheckName("incremental"): CheckDefinition(relation=relation),
            CheckName("strict"): CheckDefinition(relation=relation),
        }

        assert validate_checks(checks, {relation}, {}).unwrap() is None

    def test_reports_only_unknown_relations_in_check_declaration_order(self) -> None:
        checks = {
            CheckName("z"): CheckDefinition(relation=RelationId("missing")),
            CheckName("valid"): CheckDefinition(relation=RelationId("governs")),
            CheckName("a"): CheckDefinition(relation=RelationId("absent")),
        }

        assert validate_checks(checks, {RelationId("governs")}, {}).unwrap_err() == [
            errors.UnknownRelation(scope=("check `z`",), relation=RelationId("missing")),
            errors.UnknownRelation(scope=("check `a`",), relation=RelationId("absent")),
        ]

    def test_accepts_builtin_and_declared_file_selectors(self) -> None:
        relation = RelationId("governs")
        selector = FileSelectorName("changes")
        check = CheckDefinition(
            relation=relation,
            modes={
                ModeName("default"): CheckMode(files=FileSelectorName("all"), policy=PairSelectionPolicy.target),
                ModeName("feature"): CheckMode(files=selector, policy=PairSelectionPolicy.both),
            },
        )

        assert validate_checks({CheckName("audit"): check}, {relation}, {selector: ("tool",)}).unwrap() is None

    def test_accepts_prerequisite_cycles_between_distinct_checks(self) -> None:
        relation = RelationId("governs")
        first, second = CheckName("review"), CheckName("audit")
        checks = {
            first: CheckDefinition(relation=relation, prerequisites=(second,)),
            second: CheckDefinition(relation=relation, prerequisites=(first,)),
        }

        assert validate_checks(checks, {relation}, {}).unwrap() is None

    def test_rejects_self_reference(self) -> None:
        relation = RelationId("governs")
        name = CheckName("review")
        checks = {name: CheckDefinition(relation=relation, prerequisites=(name,))}

        assert validate_checks(checks, {relation}, {}).unwrap_err() == [
            errors.SelfPrerequisite(scope=("check `review`",)),
        ]

    def test_reports_all_unknown_references_in_declaration_order(self) -> None:
        relation = RelationId("governs")
        review = CheckName("review")
        selector = FileSelectorName("Changes")
        mode = CheckMode(files=selector, policy=PairSelectionPolicy.either)
        checks = {
            CheckName("coverage"): CheckDefinition(
                relation=RelationId("missing"),
                prerequisites=(CheckName("Review"), review, CheckName("absent")),
                modes={ModeName("feature"): mode, ModeName("default"): mode},
            ),
            review: CheckDefinition(relation=relation),
        }

        result = validate_checks(checks, {relation}, {FileSelectorName("changes"): ("tool",)})

        assert result.unwrap_err() == [
            errors.UnknownRelation(scope=("check `coverage`",), relation=RelationId("missing")),
            errors.UnknownPrerequisite(scope=("check `coverage`",), prerequisite=CheckName("Review")),
            errors.UnknownPrerequisite(scope=("check `coverage`",), prerequisite=CheckName("absent")),
            errors.UnknownFileSelector(scope=("check `coverage`", "mode `feature`"), selector=selector),
            errors.UnknownFileSelector(scope=("check `coverage`", "mode `default`"), selector=selector),
        ]
