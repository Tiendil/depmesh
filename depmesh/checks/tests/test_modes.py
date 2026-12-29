from __future__ import annotations

import pytest

from depmesh.checks import errors, resolve_check_modes
from depmesh.checks.entities import (
    CheckDefinitions,
    CheckMode,
    CheckName,
    ModeName,
    PairSelectionPolicy,
)
from depmesh.checks.tests.make import make_check
from depmesh.domain.entities import FilesetName, RelationId


class TestResolveCheckModes:
    def test_default_accepts_empty_checks(self) -> None:
        assert resolve_check_modes({}, ModeName("default"), check_names=()).unwrap() == {}

    def test_default_returns_empty_when_no_check_supports_it(self) -> None:
        mode = CheckMode(files=FilesetName("changes"), policy=PairSelectionPolicy.target)
        check = make_check(relation=RelationId("governs")).replace(modes={ModeName("feature"): mode})

        assert resolve_check_modes({CheckName("review"): check}, ModeName("default"), check_names=()).unwrap() == {}

    def test_default_selects_only_checks_with_implicit_or_explicit_defaults(self) -> None:
        default = ModeName("default")
        changes = CheckMode(files=FilesetName("changes"), policy=PairSelectionPolicy.target)
        checks = {
            CheckName("review"): make_check(relation=RelationId("governs")),
            CheckName("coverage"): make_check(relation=RelationId("tests")).replace(
                modes={ModeName("feature"): changes}
            ),
            CheckName("audit"): make_check(relation=RelationId("governed_by")).replace(modes={default: changes}),
        }

        assert resolve_check_modes(checks, default, check_names=()).unwrap() == {
            CheckName("review"): CheckMode(files=None, policy=PairSelectionPolicy.either),
            CheckName("audit"): changes,
        }

    def test_empty_filter_selects_each_declaration_of_the_requested_mode(self) -> None:
        feature = ModeName("feature")
        source = CheckMode(files=FilesetName("changes"), policy=PairSelectionPolicy.source)
        both = CheckMode(files=FilesetName("branch"), policy=PairSelectionPolicy.both)
        relation = RelationId("governs")
        checks = {
            CheckName("review"): make_check(relation=relation).replace(modes={feature: source}),
            CheckName("coverage"): make_check(relation=relation),
            CheckName("audit"): make_check(relation=relation).replace(modes={feature: both}),
        }

        assert resolve_check_modes(checks, feature, []).unwrap() == {
            CheckName("review"): source,
            CheckName("audit"): both,
        }

    @pytest.mark.parametrize("checks", [{}, {CheckName("review"): make_check(relation=RelationId("governs"))}])
    def test_reports_unknown_mode_when_no_check_declares_it(self, checks: CheckDefinitions) -> None:
        mode = ModeName("Default")

        assert resolve_check_modes(checks, mode, check_names=()).unwrap_err() == [errors.UnknownMode(mode=mode)]

    def test_explicit_names_select_only_requested_checks_once(self) -> None:
        feature = ModeName("feature")
        mode = CheckMode(files=FilesetName("changes"), policy=PairSelectionPolicy.target)
        audit = CheckName("audit")
        checks = {
            CheckName("review"): make_check(relation=RelationId("governs")).replace(modes={feature: mode}),
            audit: make_check(relation=RelationId("governed_by")).replace(modes={feature: mode}),
        }

        assert resolve_check_modes(checks, feature, [audit, audit]).unwrap() == {audit: mode}

    def test_reports_each_error_once_in_request_order_even_when_some_checks_match(self) -> None:
        feature = ModeName("feature")
        mode = CheckMode(files=FilesetName("changes"), policy=PairSelectionPolicy.either)
        review, audit = CheckName("review"), CheckName("audit")
        checks = {
            review: make_check(relation=RelationId("governs")).replace(modes={feature: mode}),
            audit: make_check(relation=RelationId("governs")),
        }
        unknown = CheckName("Review")

        result = resolve_check_modes(checks, feature, [unknown, review, audit, unknown, audit, CheckName("absent")])

        assert result.unwrap_err() == [
            errors.UnknownCheck(check=unknown),
            errors.MissingCheckMode(check=audit, mode=feature),
            errors.UnknownCheck(check=CheckName("absent")),
        ]

    def test_reports_missing_mode_for_a_named_check_even_when_no_check_declares_it(self) -> None:
        audit = CheckName("audit")
        feature = ModeName("feature")
        checks = {audit: make_check(relation=RelationId("governs"))}

        assert resolve_check_modes(checks, feature, [audit]).unwrap_err() == [
            errors.MissingCheckMode(check=audit, mode=feature),
        ]
