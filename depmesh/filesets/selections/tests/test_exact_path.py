from __future__ import annotations

from pathlib import Path

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import Bindings, FilesetCache, SelectionMatches, fileset_cache
from depmesh.filesets.entities import (
    BindingName,
    FilesetName,
    PhysicalSelectorKey,
    PhysicalSelectorOccurrence,
    SelectionLocation,
    SelectorStep,
    fileset_owner,
)
from depmesh.filesets.errors import InvalidSelection
from depmesh.filesets.selections import ExactPathSelection
from depmesh.filesets.tests.make import (
    exact,
    make_files,
    make_selection_partition,
    make_selection_validation_context,
)


@pytest.mark.usefixtures("project_settings")
class TestExactPathSelection:
    def test_discover_matches__existing_identity_is_literal_not_glob(self, tmp_path: Path) -> None:
        make_files(tmp_path, "name*.py", "name_a.py")

        with fileset_cache.scope(FilesetCache()):
            assert exact("@/name*.py").discover_matches(frozenset({BindingName("unused")})).unwrap().partitions == (
                make_selection_partition("@/name*.py"),
            )

    def test_discover_matches__keeps_missing_explicit_identity(self) -> None:

        with fileset_cache.scope(FilesetCache()):
            assert exact("@/missing.py").discover_matches(frozenset()).unwrap().partitions == (
                make_selection_partition("@/missing.py"),
            )

    @pytest.mark.parametrize("identity", ["@/directory.py", "@/"])
    def test_discover_matches__directory_has_no_matches(self, tmp_path: Path, identity: str) -> None:
        (tmp_path / "directory.py").mkdir()

        with fileset_cache.scope(FilesetCache()):
            assert exact(identity).discover_matches(frozenset()).unwrap() == SelectionMatches(())

    @pytest.mark.parametrize("target_exists", [True, False])
    def test_discover_matches__keeps_link_identity_even_when_target_is_missing(
        self, tmp_path: Path, target_exists: bool
    ) -> None:
        if target_exists:
            make_files(tmp_path, "target.py")
        (tmp_path / "link.py").symlink_to(tmp_path / "target.py")

        with fileset_cache.scope(FilesetCache()):
            assert exact("@/link.py").discover_matches(frozenset()).unwrap().partitions == (
                make_selection_partition("@/link.py"),
            )

    @pytest.mark.parametrize(("identity", "expected"), [("@/a.py", Bindings({})), ("@/b.py", None)])
    def test_match__compares_exact_identity(self, identity: str, expected: Bindings | None) -> None:
        path = ProjectPathId(identity)

        assert exact("@/a.py").match(path, frozenset({BindingName("M")})).unwrap() == expected

    def test_binding_availability__no_bindings(self) -> None:
        assert exact("@/README.md").binding_availability() == {}

    def test_is_fixed_operand__exact_path(self) -> None:
        assert exact("@/README.md").is_fixed_operand()

    def test_comparison_key__uses_file_identity(self) -> None:
        key = exact("@/a.py").comparison_key()

        assert exact("@/a.py").comparison_key() == key
        assert exact("@/b.py").comparison_key() != key

    def test_physical_selectors__locates_the_exact_path(self) -> None:
        path = ProjectPathId("@/name*.py")
        location = SelectionLocation(fileset_owner(FilesetName("source")), steps=())

        (occurrence,) = exact(path).physical_selectors(location)

        assert occurrence == PhysicalSelectorOccurrence(
            key=PhysicalSelectorKey(f"path:{path}"),
            location=SelectionLocation(location.owner, (SelectorStep("exact path", path),)),
        )

    def test_validate_in_context__allows_exact_path_in_fileset(self) -> None:
        context = make_selection_validation_context(in_fileset=True)

        assert exact("@/README.md").validate_in_context(context).is_ok()

    def test_validate_in_context__rejects_exact_path_in_rule(self) -> None:
        context = make_selection_validation_context()

        assert exact("@/README.md").validate_in_context(context).is_err(InvalidSelection)

    def test_model_validate__canonical_path_preserves_literal_text(self) -> None:
        path = "@/prospective dir/a{*name}?.py"

        assert ExactPathSelection.model_validate({"path": path}).path == path

    @pytest.mark.parametrize(
        "path", ["src/a.py", "@/src//a.py", "@/src/./a.py", "@/src/../a.py", "@/../a.py", "@/src/", "@/src/.."]
    )
    def test_model_validate__invalid_or_noncanonical_path(self, path: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            ExactPathSelection.model_validate({"path": path})
