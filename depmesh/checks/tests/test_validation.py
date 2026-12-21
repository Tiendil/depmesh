from __future__ import annotations

from depmesh.checks import errors
from depmesh.checks.entities import CheckDefinition, CheckName
from depmesh.checks.validation import validate_checks
from depmesh.domain.entities import RelationId


class TestValidateChecks:
    def test_accepts_empty_declarations(self) -> None:
        assert validate_checks({}, set()).unwrap() is None

    def test_accepts_multiple_checks_for_one_direction(self) -> None:
        relation = RelationId("governed_by")
        checks = {
            CheckName("incremental"): CheckDefinition(relation=relation),
            CheckName("strict"): CheckDefinition(relation=relation),
        }

        assert validate_checks(checks, {relation}).unwrap() is None

    def test_reports_only_unknown_relations_in_check_declaration_order(self) -> None:
        checks = {
            CheckName("z"): CheckDefinition(relation=RelationId("missing")),
            CheckName("valid"): CheckDefinition(relation=RelationId("governs")),
            CheckName("a"): CheckDefinition(relation=RelationId("absent")),
        }

        assert validate_checks(checks, {RelationId("governs")}).unwrap_err() == [
            errors.UnknownRelation(scope=("check `z`",), relation=RelationId("missing")),
            errors.UnknownRelation(scope=("check `a`",), relation=RelationId("absent")),
        ]
