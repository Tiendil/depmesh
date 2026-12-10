from __future__ import annotations

from pathlib import Path

import pydantic
import pytest

from depmesh.filesets import errors
from depmesh.filesets.entities import BindingName, Bindings
from depmesh.filesets.selections import ExactPathSelection
from depmesh.filesets.tests.make import exact, make_match_context, make_selection_context


class TestExactPathSelection:
    @pytest.mark.parametrize(("identity", "expected"), [("@/a.py", {}), ("@/b.py", None)])
    def test_match__compares_exact_identity(self, tmp_path: Path, identity: str, expected: Bindings | None) -> None:
        context = make_match_context(tmp_path, identity)

        assert exact("@/a.py").match(context, frozenset({BindingName("M")})).unwrap() == expected

    def test_binding_availability__no_bindings(self) -> None:
        assert exact("@/README.md").binding_availability() == {}

    def test_validate_in_context__allows_exact_path_in_fileset(self) -> None:
        context = make_selection_context(in_fileset=True)

        assert exact("@/README.md").validate_in_context(context).is_ok()

    def test_validate_in_context__rejects_exact_path_in_rule(self) -> None:
        context = make_selection_context()

        assert exact("@/README.md").validate_in_context(context).unwrap_err() == [
            errors.InvalidSelection(context=context.location, reason="physical selections are not allowed in rules")
        ]

    def test_model_validate__canonical_path_trims_outer_whitespace_and_retains_literal_text(self) -> None:
        path = " @/prospective dir/a{*name}?.py "

        assert ExactPathSelection.model_validate({"path": path}).path == "@/prospective dir/a{*name}?.py"

    @pytest.mark.parametrize(
        "path", ["src/a.py", "@/src//a.py", "@/src/./a.py", "@/src/../a.py", "@/../a.py", "@/src/", "@/src/.. "]
    )
    def test_model_validate__invalid_or_noncanonical_path(self, path: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            ExactPathSelection.model_validate({"path": path})
