from __future__ import annotations

from pathlib import Path

import pydantic
import pytest

from depmesh.filesets import errors
from depmesh.filesets.entities import BindingName, Bindings, FilesetName
from depmesh.filesets.selections import FilesetSelection
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    glob,
    make_match_context,
    make_selection_context,
    make_valid_catalog,
    reference,
)


class TestFilesetSelection:
    @pytest.mark.parametrize(("identity", "expected"), [("@/src/api.py", {}), ("@/other.py", None)])
    def test_match__hides_bindings_and_does_not_render_properties(
        self, tmp_path: Path, identity: str, expected: Bindings | None
    ) -> None:
        catalog = make_valid_catalog(source=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))
        context = make_match_context(tmp_path, identity, catalog)

        result = reference("source").match(context, frozenset({BindingName("package")}))

        assert result.unwrap() == expected

    def test_match__does_not_hide_referenced_ambiguity(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(source=define(ambiguous_selection(), module="{module}"))
        selection = reference("source")
        context = make_match_context(tmp_path, "@/src/library/storage/operations.py", catalog, scope=selection)

        (failure,) = selection.match(context, frozenset()).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.context == "fileset `source`"

    def test_binding_availability__no_bindings(self) -> None:
        assert reference("readme").binding_availability() == {}

    def test_referenced_filesets__returns_name_without_context_validation(self) -> None:
        assert reference("unknown").referenced_filesets() == frozenset({FilesetName("unknown")})

    def test_validate_in_context__accepts_declared_fileset(self) -> None:
        context = make_selection_context(filesets=("source",))

        assert reference("source").validate_in_context(context).is_ok()

    def test_validate_in_context__rejects_unknown_fileset(self) -> None:
        context = make_selection_context(filesets=("source",))

        assert reference("absent").validate_in_context(context).unwrap_err() == [
            errors.UnknownFileset(context=context.location, fileset=FilesetName("absent"))
        ]

    @pytest.mark.parametrize("name", [" spec.documentation.Readme ", " ", "@file"])
    def test_model_validate__preserves_exact_case_sensitive_name(self, name: str) -> None:
        assert FilesetSelection.model_validate({"fileset": name}).fileset == name

    @pytest.mark.parametrize("name", ["", "@/", "@/src"])
    def test_model_validate__invalid_fileset_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            FilesetSelection.model_validate({"fileset": name})
