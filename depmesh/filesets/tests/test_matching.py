from __future__ import annotations

from pathlib import Path

import pytest
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Result
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath
from pytest_mock import MockerFixture

from depmesh.domain.entities import FileState
from depmesh.filesets import (
    Bindings,
    FilesetCatalog,
    FilesetDefinition,
    FilesetMatcher,
    SelectionExpression,
    errors,
    validate_rule_selection,
)
from depmesh.filesets.entities import (
    BindingName,
    FilesetName,
    ResolvedProperties,
)
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    difference,
    exact,
    glob,
    intersection,
    literal,
    make_bindings,
    make_catalog_with_competing_failures,
    make_files,
    make_valid_catalog,
    reference,
    select,
    union,
    variable,
    workspace_scope,
)

pytestmark = pytest.mark.usefixtures("project_settings")


def match(catalog: FilesetCatalog, selection: SelectionExpression, path: str) -> Result[Bindings | None]:
    validate_rule_selection(catalog, selection).unwrap()
    with workspace_scope(catalog):
        return FilesetMatcher().match_selection(selection, ProjectPathId(path))


class TestFilesetMatcher:
    def test_file_state__caches_each_successful_classification_only_for_this_matcher(self, tmp_path: Path) -> None:
        paths = [ProjectPathId("@/file"), ProjectPathId("@/future"), ProjectPathId("@/directory")]
        (tmp_path / "file").touch()
        (tmp_path / "directory").mkdir()
        matcher = FilesetMatcher()
        original = [FileState.present, FileState.missing, None]
        assert [matcher.file_state(path).unwrap() for path in paths] == original

        (tmp_path / "file").rename(tmp_path / "future")
        (tmp_path / "directory").rmdir()

        assert [matcher.file_state(path).unwrap() for path in paths] == original
        fresh = FilesetMatcher()
        assert [fresh.file_state(path).unwrap() for path in paths] == [
            FileState.missing,
            FileState.present,
            FileState.missing,
        ]

    def test_file_state__retries_failed_path_resolution(self, tmp_path: Path) -> None:
        matcher = FilesetMatcher()
        path = ProjectPathId("@/link")
        (tmp_path / "link").symlink_to(tmp_path / "target")
        assert matcher.file_state(path).is_err(InvalidProjectPath)

        (tmp_path / "link").unlink()
        assert matcher.file_state(path).unwrap() == FileState.missing

    def test_match_fileset__evaluates_each_definition_once_per_identity(self, mocker: MockerFixture) -> None:
        definitions = {"f0": define(exact("@/a")), "f1": define(exact("@/b"))}
        for index in range(2, 19):
            definitions[f"f{index}"] = define(union(reference(f"f{index - 2}"), reference(f"f{index - 1}")))
        catalog = make_valid_catalog(**definitions)
        evaluate = mocker.spy(FilesetDefinition, "match_steps")
        subject = FilesetName("f18")

        with workspace_scope(catalog):
            matcher = FilesetMatcher()
            assert matcher.match_fileset(subject, ProjectPathId("@/a")).unwrap() == Bindings()
            assert matcher.match_fileset(subject, ProjectPathId("@/other")).unwrap() is None

        evaluations = [(id(call.args[0]), call.args[-1]) for call in evaluate.call_args_list]
        assert len(evaluations) == len(set(evaluations)) == 2 * len(definitions)

    def test_match_fileset__reads_workspace(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/a.py")))

        with workspace_scope(catalog):
            assert (
                FilesetMatcher().match_fileset(FilesetName("subject"), ProjectPathId("@/a.py")).unwrap() == Bindings()
            )

    @pytest.mark.parametrize(
        ("identity", "expected"), [("@/src/api.py", make_bindings(package="")), ("@/other.py", None)]
    )
    def test_match_fileset__projects_template_bindings_without_rendering(
        self, identity: str, expected: Bindings | None
    ) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"))
        path = ProjectPathId(identity)

        with workspace_scope(catalog):
            assert FilesetMatcher().match_fileset(FilesetName("subject"), path).unwrap() == expected

    def test_match_fileset__reports_nested_ambiguity_without_changing_parent_scope(self) -> None:
        catalog = make_valid_catalog(
            subject=define(reference("source")), source=define(ambiguous_selection(), module="{module}")
        )
        path = ProjectPathId("@/src/library/storage/operations.py")

        with workspace_scope(catalog):
            matcher = FilesetMatcher()
            for parent in ("first", "retry"):
                with error_scope(parent, environment=True):
                    (failure,) = matcher.match_fileset(FilesetName("subject"), path).unwrap_err()
                    following = errors.UnknownFileset(fileset=FilesetName("absent"))

                assert isinstance(failure, errors.AmbiguousSelection)
                assert failure.scope == (parent, "fileset `subject`", "fileset `source`", "union")
                assert following.scope == (parent,)

    def test_match_fileset__reports_property_failure_before_later_ambiguity(self) -> None:
        with workspace_scope(make_catalog_with_competing_failures()):
            (failure,) = (
                FilesetMatcher().match_fileset(FilesetName("subject"), ProjectPathId("@/src/api.py")).unwrap_err()
            )

        assert isinstance(failure, errors.RequiredPropertyBinding)
        assert failure.scope == (
            "fileset `subject`",
            "union",
            "property selection",
            "fileset `source`",
            "file `@/src/api.py`",
            "property `package`",
        )

    @pytest.mark.parametrize(
        ("identity", "expected"), [("@/src/api.py", {"target": "@/src/api.py"}), ("@/other.py", None)]
    )
    def test_resolve_member_properties__renders_only_members(
        self, identity: str, expected: ResolvedProperties | None
    ) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{*module}.py"), target="@/src/./{module}.py"))
        path = ProjectPathId(identity)

        with workspace_scope(catalog):
            assert FilesetMatcher().resolve_member_properties(FilesetName("subject"), path).unwrap() == expected

    def test_resolve_member_properties__propagates_matching_error(self) -> None:
        catalog = make_valid_catalog(subject=define(ambiguous_selection(), module="{module}"))
        path = ProjectPathId("@/src/library/storage/operations.py")

        with workspace_scope(catalog):
            (failure,) = FilesetMatcher().resolve_member_properties(FilesetName("subject"), path).unwrap_err()

        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.scope == ("fileset `subject`", "union")

    def test_resolve_member_properties__member_with_no_properties_returns_empty_map(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/README.md")))

        with workspace_scope(catalog):
            properties = (
                FilesetMatcher()
                .resolve_member_properties(FilesetName("subject"), ProjectPathId("@/README.md"))
                .unwrap()
            )
        assert properties == {}

    @pytest.mark.parametrize(
        ("path", "subject"),
        [
            ("@/src/tests/test_api.py", "@/src/api.py"),
            ("@/src/core/nested/tests/test_api.py", "@/src/core/nested/api.py"),
        ],
    )
    def test_resolve_member_properties__normalizes_path_property_after_substitution(
        self, path: str, subject: str
    ) -> None:
        catalog = make_valid_catalog(
            subject=define(
                glob("@/src/{**package}/tests/test_{*module}.py"),
                named_for="@/src/{package?}/{module}.py",
            )
        )

        with workspace_scope(catalog):
            properties = (
                FilesetMatcher().resolve_member_properties(FilesetName("subject"), ProjectPathId(path)).unwrap()
            )
        assert properties == {"named_for": subject}

    def test_resolve_member_properties__empty_capture_is_substituted_and_empty_rendered_values_omitted(self) -> None:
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

        with workspace_scope(catalog):
            properties = (
                FilesetMatcher()
                .resolve_member_properties(FilesetName("subject"), ProjectPathId("@/src/api.py"))
                .unwrap()
            )
        assert properties == {
            "module": "api",
            "text": "beforeafter",
            "whitespace": "  literal  ",
        }

    @pytest.mark.parametrize(
        ("path", "expected"),
        [("@/src/api.py", {"module": "ffun.api"}), ("@/README.md", {})],
    )
    def test_resolve_member_properties__optional_template_omits_unbound_name(
        self, path: str, expected: dict[str, str]
    ) -> None:
        catalog = make_valid_catalog(
            subject=define(
                union(glob("@/src/{*module}.py"), exact("@/README.md")),
                module="ffun.{module?}",
            )
        )

        with workspace_scope(catalog):
            properties = (
                FilesetMatcher().resolve_member_properties(FilesetName("subject"), ProjectPathId(path)).unwrap()
            )
        assert properties == expected

    def test_resolve_member_properties__optional_template_omits_missing_binding(self) -> None:
        catalog = make_valid_catalog(
            base=define(exact("@/a.py"), module="", kind="code"),
            subject=define(select("base", module=variable("M", optional=True)), module="ffun.{M?}"),
        )

        with workspace_scope(catalog):
            properties = (
                FilesetMatcher().resolve_member_properties(FilesetName("subject"), ProjectPathId("@/a.py")).unwrap()
            )
        assert properties == {}

    def test_resolve_member_properties__required_template_fails_on_empty_capture(self) -> None:
        catalog = make_valid_catalog(
            subject=define(glob("@/src/{**package}/{*module}.py"), package="{package}"),
        )

        with workspace_scope(catalog):
            result = FilesetMatcher().resolve_member_properties(FilesetName("subject"), ProjectPathId("@/src/api.py"))

        assert result.unwrap_err() == [
            errors.RequiredPropertyBinding(
                scope=("fileset `subject`", "file `@/src/api.py`", "property `package`"),
                binding=BindingName("package"),
                template="{package}",
            )
        ]

    def test_resolve_member_properties__required_template_fails_on_missing_property_binding(self) -> None:
        catalog = make_valid_catalog(
            source=define(exact("@/a.py"), module=""),
            subject=define(select("source", module=variable("M", optional=True)), module="{M}"),
        )

        with workspace_scope(catalog):
            result = FilesetMatcher().resolve_member_properties(FilesetName("subject"), ProjectPathId("@/a.py"))
        assert result.is_err(errors.RequiredPropertyBinding)

    def test_resolve_member_properties__optional_omission_does_not_hide_required_failure(self) -> None:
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

        with workspace_scope(catalog):
            result = FilesetMatcher().resolve_member_properties(FilesetName("subject"), ProjectPathId("@/src/api.py"))
        assert result.is_err(errors.RequiredPropertyBinding)

    def test_resolve_member_properties__substitution_preserves_literal_capture_text(self) -> None:
        catalog = make_valid_catalog(subject=define(glob("@/src/{*module}.py"), module="before{module}after"))
        path = ProjectPathId("@/src/{other?}$M[*].py")

        with workspace_scope(catalog):
            properties = FilesetMatcher().resolve_member_properties(FilesetName("subject"), path).unwrap()
        assert properties == {"module": "before{other?}$M[*]after"}

    def test_resolve_member_properties__invalid_rendered_path_is_an_error(self) -> None:
        catalog = make_valid_catalog(subject=define(exact("@/a.py"), path="@/../outside.py"))

        with workspace_scope(catalog):
            result = FilesetMatcher().resolve_member_properties(FilesetName("subject"), ProjectPathId("@/a.py"))
        assert result.is_err(InvalidProjectPath)

    def test_resolve_member_properties__rendered_path_pointing_through_symlink_is_rejected(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "link.py").symlink_to(tmp_path / "target.py")
        catalog = make_valid_catalog(subject=define(exact("@/a.py"), path="@/link.py"))

        with workspace_scope(catalog):
            result = FilesetMatcher().resolve_member_properties(FilesetName("subject"), ProjectPathId("@/a.py"))
        assert result.is_err(InvalidProjectPath)

    def test_resolve_member_properties__bare_reference_skips_inherited_properties(self) -> None:
        catalog = make_valid_catalog(
            source=define(glob("@/src/{**package}/{*module}.py"), package="{package}", kind="code"),
            subject=define(reference("source"), kind="alias"),
        )

        with workspace_scope(catalog):
            properties = (
                FilesetMatcher()
                .resolve_member_properties(FilesetName("subject"), ProjectPathId("@/src/api.py"))
                .unwrap()
            )
        assert properties == {"kind": "alias"}

    @pytest.mark.parametrize(
        ("path", "expected"),
        [("@/src/minus-minus.py", None), ("@/src/minus-plus.py", {"module": "minus"})],
    )
    def test_resolve_member_properties__difference_excludes_compatible_assignments(
        self, path: str, expected: dict[str, str] | None
    ) -> None:
        catalog = make_valid_catalog(
            subject=define(
                difference(glob("@/src/{*M}-*.py"), glob("@/src/*-{*M}.py")),
                module="{M}",
            )
        )

        with workspace_scope(catalog):
            properties = (
                FilesetMatcher().resolve_member_properties(FilesetName("subject"), ProjectPathId(path)).unwrap()
            )
        assert properties == expected

    def test_resolve_member_properties__selector_matches_canonical_path_property(self) -> None:
        catalog = make_valid_catalog(
            source=define(glob("@/src/{*module}.py"), target="@/src/./{module}.py"),
            subject=define(select("source", target=literal("@/src/api.py")), kind="selected"),
        )

        with workspace_scope(catalog):
            properties = (
                FilesetMatcher()
                .resolve_member_properties(FilesetName("subject"), ProjectPathId("@/src/api.py"))
                .unwrap()
            )
        assert properties == {"kind": "selected"}

    def test_match_selection__shares_definition_bindings_before_projection(self, mocker: MockerFixture) -> None:
        catalog = make_valid_catalog(source=define(glob("@/src/{*module}.py"), module="{module}"))
        path = ProjectPathId("@/src/api.py")
        scoped = select("source", module=variable("M"))
        catalog_wide = select(None, module=variable("N"))
        evaluate = mocker.spy(FilesetDefinition, "match_steps")

        with workspace_scope(catalog):
            matcher = FilesetMatcher()
            assert matcher.match_selection(reference("source"), path).unwrap() == Bindings()
            assert matcher.match_selection(scoped, path).unwrap() == make_bindings(M="api")
            assert matcher.match_selection(catalog_wide, path).unwrap() == make_bindings(N="api")

        assert evaluate.call_count == 1

    def test_match_selection__exact_member_matches_across_file_changes(self, tmp_path: Path) -> None:
        catalog = make_valid_catalog(source=define(exact("@/src/a.py")))
        selection = reference("source")
        assert match(catalog, selection, "@/src/a.py").unwrap() is not None

        make_files(tmp_path, "src/a.py")
        assert match(catalog, selection, "@/src/a.py").unwrap() is not None

        (tmp_path / "src/a.py").unlink()
        assert match(catalog, selection, "@/src/a.py").unwrap() is not None

    def test_match_selection__empty_union_has_no_members(self) -> None:
        catalog = make_valid_catalog(source=define(union()))

        assert match(catalog, reference("source"), "@/a.py").unwrap() is None

    def test_match_selection__bare_fileset_reference_supplies_no_bindings_and_skips_templates(self) -> None:
        catalog = make_valid_catalog(
            source=define(glob("@/src/{**package}/{*module}.py"), package="{package}", kind="code"),
        )

        assert match(catalog, reference("source"), "@/src/api.py").unwrap() == Bindings()

    def test_match_selection__nonmember_returns_none(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py")))

        assert match(catalog, reference("source"), "@/b.py").unwrap() is None

    @pytest.mark.parametrize("optional", [False, True])
    def test_match_selection__identity_binding_is_canonical_and_always_present(self, optional: bool) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py")))
        selection = select("source", identity=variable("P", optional=optional))

        assert match(catalog, selection, "@/a.py").unwrap() == make_bindings(P="@/a.py")

    def test_match_selection__explicit_intersection_can_combine_bindings_from_separate_maps(self) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), kind="code"),
            second=define(reference("first"), module="library"),
        )
        selection = intersection(
            select("first", kind=variable("K")),
            select("second", module=variable("M")),
        )

        assert match(catalog, selection, "@/a.py").unwrap() == make_bindings(K="code", M="library")

    def test_match_selection__catalog_wide_selector_conflicting_bindings_are_ambiguous(self) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), module="library"),
            second=define(reference("first"), module="storage"),
        )
        selection = select(None, module=variable("M"))

        (failure,) = match(catalog, selection, "@/a.py").unwrap_err()
        assert isinstance(failure, errors.AmbiguousSelection)
        assert failure.identity == "@/a.py"
        assert failure.scope == ("rule selection", "property selection")
        assert {failure.first[BindingName("M")], failure.second[BindingName("M")]} == {"library", "storage"}

    def test_match_selection__explicit_rule_union_rejects_conflicting_shared_variable(self) -> None:
        catalog = make_valid_catalog(
            first=define(exact("@/a.py"), module="library"),
            second=define(reference("first"), module="storage"),
        )
        selection = union(select("first", module=variable("M")), select("second", module=variable("M")))

        assert match(catalog, selection, "@/a.py").is_err(errors.AmbiguousSelection)

    def test_match_selection__existing_directory_does_not_match_rule_selection(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").mkdir()
        catalog = make_valid_catalog(source=define(exact("@/a.py"), module="a"))

        assert match(catalog, select("source", module=variable("M")), "@/a.py").unwrap() is None
