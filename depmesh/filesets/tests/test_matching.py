from __future__ import annotations

import os
from pathlib import Path

import pytest
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Result
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from pytest_mock import MockerFixture

from depmesh.filesets import (
    Bindings,
    FilesetCatalog,
    SelectionExpression,
    errors,
    is_fileset_member,
    match_selection,
    resolve_fileset_properties,
    validate_rule_selection,
)
from depmesh.filesets.context import validate_known_fileset
from depmesh.filesets.entities import (
    BindingName,
    FilesetName,
    ResolvedProperties,
)
from depmesh.filesets.matching import match_fileset, resolve_member_properties
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    difference,
    exact,
    glob,
    intersection,
    literal,
    make_bindings,
    make_valid_catalog,
    reference,
    select,
    union,
    variable,
    workspace_scope,
)

pytestmark = pytest.mark.usefixtures("project_settings")


def member(catalog: FilesetCatalog, path: str, fileset: str = "subject") -> Result[bool]:
    with workspace_scope(catalog):
        return is_fileset_member(FilesetName(fileset), ProjectPathId(path))


def resolve(catalog: FilesetCatalog, path: str, fileset: str = "subject") -> Result[ResolvedProperties | None]:
    with workspace_scope(catalog):
        return resolve_fileset_properties(FilesetName(fileset), ProjectPathId(path))


def match(catalog: FilesetCatalog, selection: SelectionExpression, path: str) -> Result[Bindings | None]:
    validate_rule_selection(catalog, selection).unwrap()
    with workspace_scope(catalog):
        return match_selection(selection, ProjectPathId(path))


class TestMatchFileset:
    def test_reads_workspace_when_matching(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/a.py")))

        with workspace_scope(catalog):
            assert match_fileset(FilesetName("subject"), ProjectPathId("@/a.py")).unwrap() == Bindings()

    @pytest.mark.parametrize(
        ("identity", "expected"), [("@/src/api.py", make_bindings(package="")), ("@/other.py", None)]
    )
    def test_projects_template_bindings_without_rendering(self, identity: str, expected: Bindings | None) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))
        path = ProjectPathId(identity)

        with workspace_scope(catalog):
            assert match_fileset(FilesetName("subject"), path).unwrap() == expected

    def test_reports_nested_ambiguity_without_changing_parent_scope(self) -> None:
        catalog = make_valid_catalog(
            subject=define(reference("source")), source=define(ambiguous_selection(), module="{module}")
        )
        path = ProjectPathId("@/src/library/storage/operations.py")

        with workspace_scope(catalog):
            with error_scope("rule selection", environment=True):
                (failure,) = match_fileset(FilesetName("subject"), path).unwrap_err()
                (following,) = validate_known_fileset(FilesetName("absent")).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.scope == ("rule selection", "fileset `subject`", "fileset `source`", "union")
        assert following.scope == ("rule selection",)


class TestIsFilesetMember:
    def test_membership_accepts_existing_and_prospective_files(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/src/a.py")))
        assert member(catalog, "@/src/a.py").unwrap()

        path = tmp_path / "src/a.py"
        path.parent.mkdir()
        path.write_text("", encoding="utf-8")
        assert member(catalog, "@/src/a.py").unwrap()

        path.unlink()
        assert member(catalog, "@/src/a.py").unwrap()

    def test_nonmember_is_false(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/src/a.py")))

        assert not member(catalog, "@/src/b.py").unwrap()

    def test_empty_union_has_no_members(self) -> None:
        catalog = make_valid_catalog(subject=define(union()))

        assert not member(catalog, "@/a.py").unwrap()

    def test_unknown_fileset_fails(self) -> None:
        assert member(make_valid_catalog(), "@/a.py").unwrap_err() == [
            errors.UnknownFileset(scope=("fileset query",), fileset=FilesetName("subject"))
        ]

    def test_existing_directory_is_not_a_member(self, tmp_path: Path) -> None:
        (tmp_path / "data.py").mkdir()
        catalog = make_valid_catalog(subject=define(glob("@/*.py")))

        assert not member(catalog, "@/data.py").unwrap()

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO creation is unavailable.")
    def test_nonregular_entry_is_not_a_member(self, tmp_path: Path) -> None:
        os.mkfifo(tmp_path / "pipe.py")
        catalog = make_valid_catalog(subject=define(exact("@/pipe.py")))

        assert not member(catalog, "@/pipe.py").unwrap()

    @pytest.mark.parametrize("target_exists", [False, True])
    def test_symlink_is_rejected_even_if_target_is_missing(self, tmp_path: Path, target_exists: bool) -> None:
        target = tmp_path / "target.py"
        if target_exists:
            target.write_text("", encoding="utf-8")
        (tmp_path / "link.py").symlink_to(target)
        catalog = make_valid_catalog(subject=define(exact("@/link.py")))

        assert member(catalog, "@/link.py").is_err(InvalidProjectPath)

    def test_filesystem_access_failure_is_not_missing(self, tmp_path: Path, mocker: MockerFixture) -> None:
        path = tmp_path / "locked.py"
        original_lstat = Path.lstat

        def lstat(target: Path) -> os.stat_result:
            if target == path:
                raise PermissionError("permission denied")
            return original_lstat(target)

        mocker.patch.object(Path, "lstat", autospec=True, side_effect=lstat)
        catalog = make_valid_catalog(subject=define(exact("@/locked.py")))

        assert member(catalog, "@/locked.py").is_err(PathResolutionFailed)

    def test_bare_membership_does_not_render_required_empty_property(self) -> None:
        catalog = make_valid_catalog(
            subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"),
        )

        assert member(catalog, "@/src/api.py").unwrap()

    def test_membership_still_resolves_required_properties_of_referenced_selector(self) -> None:
        catalog = make_valid_catalog(
            source=define(glob("@/src/{**package}/{*module}.py"), package="{package}"),
            subject=define(select("source", package=literal("core"))),
        )

        (failure,) = member(catalog, "@/src/api.py").unwrap_err()
        assert isinstance(failure, errors.RequiredPropertyBinding)
        assert failure.scope == (
            "fileset query",
            "fileset `subject`",
            "property selection",
            "fileset `source`",
            "file `@/src/api.py`",
            "property `package`",
        )

    def test_bare_membership_still_rejects_relevant_ambiguity(self) -> None:
        catalog = make_valid_catalog(subject=define(ambiguous_selection(), module="{module}"))

        assert member(catalog, "@/src/library/storage/operations.py").is_err(errors.AmbiguousSelection)

    def test_invalid_glob_path_is_not_an_ordinary_nonmatch(self) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/../*.py")))

        assert member(catalog, "@/a.py").is_err(InvalidProjectPath)


class TestResolveMemberProperties:
    @pytest.mark.parametrize(
        ("identity", "expected"), [("@/src/api.py", {"target": "@/src/api.py"}), ("@/other.py", None)]
    )
    def test_renders_only_members(self, identity: str, expected: ResolvedProperties | None) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{*module}.py"), target="@/src/./{module}.py"))
        path = ProjectPathId(identity)

        with workspace_scope(catalog):
            assert resolve_member_properties(FilesetName("subject"), path).unwrap() == expected

    def test_propagates_render_error(self) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))
        path = ProjectPathId("@/src/api.py")

        with workspace_scope(catalog):
            result = resolve_member_properties(FilesetName("subject"), path)

        assert result.is_err(errors.RequiredPropertyBinding)

    def test_propagates_matching_error(self) -> None:
        catalog = make_valid_catalog(subject=define(ambiguous_selection(), module="{module}"))
        path = ProjectPathId("@/src/library/storage/operations.py")

        with workspace_scope(catalog):
            assert resolve_member_properties(FilesetName("subject"), path).is_err(errors.AmbiguousSelection)


class TestResolveFilesetProperties:
    def test_member_with_no_properties_returns_empty_map(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/README.md")))

        assert resolve(catalog, "@/README.md").unwrap() == {}

    def test_nonmember_returns_none(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/README.md"), kind="documentation"))

        assert resolve(catalog, "@/other.md").unwrap() is None

    def test_unknown_fileset_fails(self) -> None:
        assert resolve(make_valid_catalog(), "@/a.py").is_err(errors.UnknownFileset)

    @pytest.mark.parametrize(
        ("path", "subject"),
        [
            ("@/src/tests/test_api.py", "@/src/api.py"),
            ("@/src/core/nested/tests/test_api.py", "@/src/core/nested/api.py"),
        ],
    )
    def test_normalizes_path_property_after_substitution(self, path: str, subject: str) -> None:
        catalog = make_valid_catalog(
            subject=define(
                glob("@/src/{**package}/tests/test_{*module}.py"),
                named_for="@/src/{package?}/{module}.py",
            )
        )

        assert resolve(catalog, path).unwrap() == {"named_for": subject}

    def test_empty_capture_is_substituted_and_empty_rendered_values_omitted(self) -> None:
        catalog = make_valid_catalog(
            subject=define(
                glob("src/{**package}/{*module}.py"),
                module="{module}",
                empty="{package?}",
                text="before{package?}after",
                constant="",
                whitespace="  literal  ",
            )
        )

        assert resolve(catalog, "@/src/api.py").unwrap() == {
            "module": "api",
            "text": "beforeafter",
            "whitespace": "  literal  ",
        }

    @pytest.mark.parametrize(
        ("path", "expected"),
        [("@/src/api.py", {"module": "ffun.api"}), ("@/README.md", {})],
    )
    def test_optional_template_omits_property_for_unbound_name(self, path: str, expected: dict[str, str]) -> None:
        catalog = make_valid_catalog(
            subject=define(
                union(glob("@/src/{*module}.py"), exact("@/README.md")),
                module="ffun.{module?}",
            )
        )

        assert resolve(catalog, path).unwrap() == expected

    def test_optional_template_omits_property_for_missing_binding(self) -> None:
        catalog = make_valid_catalog(
            base=define(exact("@/a.py"), module="", kind="code"),
            subject=define(select("base", module=variable("M", optional=True)), module="ffun.{M?}"),
        )

        assert resolve(catalog, "@/a.py").unwrap() == {}

    def test_required_template_fails_on_empty_capture(self) -> None:
        catalog = make_valid_catalog(
            subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"),
        )

        assert resolve(catalog, "@/src/api.py").unwrap_err() == [
            errors.RequiredPropertyBinding(
                scope=("fileset query", "fileset `subject`", "file `@/src/api.py`", "property `package`"),
                binding=BindingName("package"),
                template="{package}",
            )
        ]

    def test_required_template_fails_on_missing_property_binding(self) -> None:
        catalog = make_valid_catalog(
            source=define(exact("@/a.py"), module=""),
            subject=define(select("source", module=variable("M", optional=True)), module="{M}"),
        )

        assert resolve(catalog, "@/a.py").is_err(errors.RequiredPropertyBinding)

    def test_required_reference_failure_is_not_hidden_by_earlier_optional_omission(self) -> None:
        catalog = make_valid_catalog(
            metadata=define(exact("@/src/api.py"), tag=""),
            subject=define(
                intersection(
                    glob("@/src/{**package}/{*module}.py"),
                    select("metadata", tag=variable("tag", optional=True)),
                ),
                text="{tag?}{package}",
            ),
        )

        assert resolve(catalog, "@/src/api.py").is_err(errors.RequiredPropertyBinding)

    def test_substituted_capture_text_is_not_interpreted_again(self) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{*module}.py"), module="before{module}after"))

        assert resolve(catalog, "@/src/{other?}$M[*].py").unwrap() == {"module": "before{other?}$M[*]after"}

    def test_invalid_rendered_path_is_an_error(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/a.py"), path="@/../outside.py"))

        assert resolve(catalog, "@/a.py").is_err(InvalidProjectPath)

    def test_rendered_path_pointing_through_symlink_is_rejected(self, tmp_path: Path) -> None:
        (tmp_path / "link.py").symlink_to(tmp_path / "target.py")
        catalog = make_valid_catalog(subject=define(exact("@/a.py"), path="@/link.py"))

        assert resolve(catalog, "@/a.py").is_err(InvalidProjectPath)

    def test_bare_reference_does_not_render_or_inherit_referenced_properties(self) -> None:
        catalog = make_valid_catalog(
            source=define(glob("@/src/{**package}/{*module}.py"), package="{package}", kind="code"),
            subject=define(reference("source"), kind="alias"),
        )

        assert resolve(catalog, "@/src/api.py").unwrap() == {"kind": "alias"}

    @pytest.mark.parametrize(
        ("path", "expected"),
        [("@/src/minus-minus.py", None), ("@/src/minus-plus.py", {"module": "minus"})],
    )
    def test_difference_excludes_only_compatible_binding_assignments(
        self, path: str, expected: dict[str, str] | None
    ) -> None:
        catalog = make_valid_catalog(
            subject=define(
                difference(glob("@/src/{*M}-*.py"), glob("@/src/*-{*M}.py")),
                module="{M}",
            )
        )

        assert resolve(catalog, path).unwrap() == expected

    def test_existing_directory_has_no_resolved_property_map(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").mkdir()
        catalog = make_valid_catalog(subject=define(exact("@/a.py"), module="a"))

        assert resolve(catalog, "@/a.py").unwrap() is None

    def test_fileset_selector_can_match_canonical_literal_path_property(self) -> None:
        catalog = make_valid_catalog(
            source=define(glob("@/src/{*module}.py"), target="@/src/./{module}.py"),
            subject=define(select("source", target=literal("@/src/api.py")), kind="selected"),
        )

        assert resolve(catalog, "@/src/api.py").unwrap() == {"kind": "selected"}


class TestMatchSelection:
    def test_bare_fileset_reference_supplies_no_bindings_and_skips_templates(self) -> None:
        catalog = make_valid_catalog(
            source=define(glob("@/src/{**package}/{*module}.py"), package="{package}", kind="code"),
        )

        assert match(catalog, reference("source"), "@/src/api.py").unwrap() == Bindings()

    def test_nonmember_returns_none(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py")))

        assert match(catalog, reference("source"), "@/b.py").unwrap() is None

    @pytest.mark.parametrize("optional", [False, True])
    def test_identity_binding_is_canonical_and_always_present(self, optional: bool) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py")))
        selection = select("source", identity=variable("P", optional=optional))

        assert match(catalog, selection, "@/a.py").unwrap() == make_bindings(P="@/a.py")

    def test_explicit_intersection_can_combine_bindings_from_separate_maps(self) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), kind="code"),
            second=define(exact("@/a.py"), module="library"),
        )
        selection = intersection(
            select("first", kind=variable("K")),
            select("second", module=variable("M")),
        )

        assert match(catalog, selection, "@/a.py").unwrap() == make_bindings(K="code", M="library")

    def test_catalog_wide_selector_conflicting_bindings_are_ambiguous(self) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), module="library"),
            second=define(exact("@/a.py"), module="storage"),
        )
        selection = select(None, module=variable("M"))

        (failure,) = match(catalog, selection, "@/a.py").unwrap_err()
        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.identity == "@/a.py"
        assert failure.scope == ("rule selection", "property selection")
        assert {failure.first[BindingName("M")], failure.second[BindingName("M")]} == {"library", "storage"}

    def test_explicit_rule_union_rejects_conflicting_shared_variable(self) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), module="library"),
            second=define(exact("@/a.py"), module="storage"),
        )
        selection = union(select("first", module=variable("M")), select("second", module=variable("M")))

        assert match(catalog, selection, "@/a.py").is_err(errors.AmbiguousSelection)

    def test_existing_directory_does_not_match_rule_selection(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").mkdir()
        catalog = make_valid_catalog(source=define(exact("@/a.py"), module="a"))

        assert match(catalog, select("source", module=variable("M")), "@/a.py").unwrap() is None
