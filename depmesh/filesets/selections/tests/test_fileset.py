from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath

from depmesh.filesets import Bindings, FilesetDiscovery, FilesetMatcher, errors
from depmesh.filesets.entities import BindingName, FilesetName
from depmesh.filesets.selections import FilesetSelection
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    difference,
    exact,
    glob,
    make_files,
    make_selection_partition,
    make_selection_validation_context,
    make_valid_catalog,
    reference,
    workspace_scope,
)


@pytest.mark.usefixtures("project_settings")
class TestFilesetSelection:
    def test_discover_matches__follows_references_and_hides_bindings_without_rendering(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/api.py", "src/other/api.py", "src/excluded/api.py", "other.py")
        catalog = make_valid_catalog(
            alias=define(reference("source")),
            source=define(
                difference(glob("@/src/{**package}/api.py"), exact("@/src/excluded/api.py")), package="{package}"
            ),
        )

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            assert reference("alias").discover_matches(
                discovery, frozenset({BindingName("package")})
            ).unwrap().partitions == (
                make_selection_partition("@/src/api.py", "@/src/other/api.py"),
            )

    def test_discover_matches__propagates_referenced_discovery_error(self, tmp_path: Path) -> None:
        (tmp_path / "linked").symlink_to(tmp_path)

        with workspace_scope(make_valid_catalog(source=define(glob("@/linked/*.py")))):
            discovery = FilesetDiscovery()
            assert reference("source").discover_matches(discovery, frozenset()).is_err(InvalidProjectPath)

    def test_discover_matches__does_not_hide_referenced_ambiguity(self, tmp_path: Path) -> None:
        make_files(tmp_path, "src/library/storage/operations.py")
        catalog = make_valid_catalog(source=define(ambiguous_selection(), module="{module}"))
        selection = reference("source")

        with workspace_scope(catalog):
            discovery = FilesetDiscovery()
            (failure,) = selection.discover_matches(discovery, frozenset()).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.scope == ("fileset `source`", "union")

    @pytest.mark.parametrize(("identity", "expected"), [("@/src/api.py", Bindings()), ("@/other.py", None)])
    def test_match__hides_bindings_and_does_not_render_properties(
        self, identity: str, expected: Bindings | None
    ) -> None:
        catalog = make_valid_catalog(source=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))
        path = ProjectPathId(identity)

        with workspace_scope(catalog):
            result = reference("source").match(FilesetMatcher(), path, frozenset({BindingName("package")}))

        assert result.unwrap() == expected

    def test_match__does_not_hide_referenced_ambiguity(self) -> None:
        catalog = make_valid_catalog(source=define(ambiguous_selection(), module="{module}"))
        selection = reference("source")
        path = ProjectPathId("@/src/library/storage/operations.py")

        with workspace_scope(catalog):
            (failure,) = selection.match(FilesetMatcher(), path, frozenset()).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.scope == ("fileset `source`", "union")

    def test_binding_availability__no_bindings(self) -> None:
        assert reference("readme").binding_availability() == {}

    def test_is_fixed_operand__does_not_follow_reference(self) -> None:
        assert reference("readme").is_fixed_operand()

    def test_comparison_key__uses_literal_fileset_name(self) -> None:
        key = reference("source").comparison_key()

        assert reference("source").comparison_key() == key
        assert reference("alias").comparison_key() != key

    def test_referenced_filesets__returns_name_without_context_validation(self) -> None:
        assert reference("unknown").referenced_filesets() == frozenset({FilesetName("unknown")})

    def test_validate_in_context__accepts_declared_fileset(self) -> None:
        context = make_selection_validation_context(filesets=("source",))

        assert reference("source").validate_in_context(context).is_ok()

    def test_validate_in_context__rejects_unknown_fileset(self) -> None:
        context = make_selection_validation_context(filesets=("source",))

        assert reference("absent").validate_in_context(context).unwrap_err() == [
            errors.UnknownFileset(fileset=FilesetName("absent"))
        ]

    @pytest.mark.parametrize("name", ["spec.documentation.Readme", "@file", " "])
    def test_model_validate__preserves_literal_fileset_name(self, name: str) -> None:
        assert FilesetSelection.model_validate({"fileset": name}).fileset == name

    @pytest.mark.parametrize("name", ["", "@/", "@/src"])
    def test_model_validate__invalid_fileset_name(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            FilesetSelection.model_validate({"fileset": name})
