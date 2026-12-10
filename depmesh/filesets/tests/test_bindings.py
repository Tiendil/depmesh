from __future__ import annotations

import pytest

from depmesh.filesets.bindings import merge_bindings, restrict_bindings
from depmesh.filesets.entities import MISSING, BindingName, Bindings
from depmesh.filesets.tests.make import make_bindings


class TestRestrictBindings:
    def test_keeps_selected_values_including_missing_and_empty(self) -> None:
        bindings = make_bindings(M=MISSING, E="", A="text", other="unused")

        restricted = restrict_bindings(
            bindings,
            frozenset({BindingName("M"), BindingName("E"), BindingName("A"), BindingName("U")}),
        )

        assert restricted == make_bindings(M=MISSING, E="", A="text")

    def test_no_relevant_names(self) -> None:
        assert restrict_bindings(make_bindings(M="value"), frozenset()) == {}


class TestMergeBindings:
    @pytest.mark.parametrize(
        ("matches", "expected"),
        [
            ((), {}),
            ((make_bindings(A="text"), make_bindings(B="other")), {"A": "text", "B": "other"}),
            ((make_bindings(M=MISSING), {}, make_bindings(M=MISSING)), {"M": MISSING}),
            ((make_bindings(E=""), make_bindings(E="")), {"E": ""}),
            ((make_bindings(M="left"), make_bindings(M="right")), None),
            ((make_bindings(M=MISSING), make_bindings(M="")), None),
            ((make_bindings(M=MISSING), make_bindings(M="MISSING")), None),
        ],
    )
    def test_compatible_values_merge_and_incompatible_values_do_not_match(
        self, matches: tuple[Bindings, ...], expected: Bindings | None
    ) -> None:
        assert merge_bindings(matches) == expected
