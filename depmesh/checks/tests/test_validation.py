from __future__ import annotations

from depmesh.checks import errors
from depmesh.checks.entities import (
    CheckMode,
    CheckName,
    ModeName,
    PairSelectionPolicy,
)
from depmesh.checks.tests.make import make_check
from depmesh.checks.validation import validate_checks
from depmesh.domain.entities import FilesetName, RelationId


class TestValidateChecks:
    def test_accepts_empty_declarations(self) -> None:
        assert validate_checks({}, set(), set()).unwrap() is None

    def test_accepts_multiple_checks_for_one_direction(self) -> None:
        relation = RelationId("governed_by")
        checks = {
            CheckName("incremental"): make_check(relation=relation),
            CheckName("strict"): make_check(relation=relation),
        }

        assert validate_checks(checks, {relation}, set()).unwrap() is None

    def test_reports_only_unknown_relations_in_check_declaration_order(self) -> None:
        checks = {
            CheckName("z"): make_check(relation=RelationId("missing")),
            CheckName("valid"): make_check(relation=RelationId("governs")),
            CheckName("a"): make_check(relation=RelationId("absent")),
        }

        assert validate_checks(checks, {RelationId("governs")}, set()).unwrap_err() == [
            errors.UnknownRelation(scope=("check `z`",), relation=RelationId("missing")),
            errors.UnknownRelation(scope=("check `a`",), relation=RelationId("absent")),
        ]

    def test_accepts_unrestricted_modes_and_declared_filesets(self) -> None:
        relation = RelationId("governs")
        fileset = FilesetName("changes")
        check = make_check(relation=relation).replace(
            modes={
                ModeName("default"): CheckMode(files=None, policy=PairSelectionPolicy.target),
                ModeName("feature"): CheckMode(files=fileset, policy=PairSelectionPolicy.both),
            }
        )

        assert validate_checks({CheckName("audit"): check}, {relation}, {fileset}).unwrap() is None

    def test_accepts_prerequisite_cycles_between_distinct_checks(self) -> None:
        relation = RelationId("governs")
        first, second = CheckName("review"), CheckName("audit")
        checks = {
            first: make_check(relation=relation).replace(prerequisites=(second,)),
            second: make_check(relation=relation).replace(prerequisites=(first,)),
        }

        assert validate_checks(checks, {relation}, set()).unwrap() is None

    def test_rejects_self_reference(self) -> None:
        relation = RelationId("governs")
        name = CheckName("review")
        checks = {name: make_check(relation=relation).replace(prerequisites=(name,))}

        assert validate_checks(checks, {relation}, set()).unwrap_err() == [
            errors.SelfPrerequisite(scope=("check `review`",)),
        ]

    def test_reports_all_unknown_references_in_declaration_order(self) -> None:
        relation = RelationId("governs")
        review = CheckName("review")
        fileset = FilesetName("Changes")
        mode = CheckMode(files=fileset, policy=PairSelectionPolicy.either)
        checks = {
            CheckName("coverage"): make_check(relation=RelationId("missing")).replace(
                prerequisites=(CheckName("Review"), review, CheckName("absent")),
                modes={ModeName("feature"): mode, ModeName("default"): mode},
            ),
            review: make_check(relation=relation),
        }

        result = validate_checks(checks, {relation}, {FilesetName("changes")})

        assert result.unwrap_err() == [
            errors.UnknownRelation(scope=("check `coverage`",), relation=RelationId("missing")),
            errors.UnknownPrerequisite(scope=("check `coverage`",), prerequisite=CheckName("Review")),
            errors.UnknownPrerequisite(scope=("check `coverage`",), prerequisite=CheckName("absent")),
            errors.UnknownCheckFileset(scope=("check `coverage`", "mode `feature`"), fileset=fileset),
            errors.UnknownCheckFileset(scope=("check `coverage`", "mode `default`"), fileset=fileset),
        ]
