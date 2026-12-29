from __future__ import annotations

import pydantic
import pytest
from pytest_mock import MockerFixture

from depmesh.filesets import GitSelection, errors
from depmesh.filesets.entities import GitRevision
from depmesh.filesets.selections.git import GitDiffInput, GitUntrackedInput, _parse_git_paths, parse_git_input


class TestParseGitInput:
    @pytest.mark.parametrize(
        ("descriptor", "expected"),
        [
            ({"git": "diff", "revision": "HEAD"}, GitSelection.diff(GitRevision("HEAD"), staged=False)),
            ({"git": "untracked"}, GitSelection.untracked()),
        ],
    )
    def test_selects_the_requested_operation(self, descriptor: dict[str, object], expected: GitSelection) -> None:
        assert parse_git_input(descriptor).selection() == expected

    @pytest.mark.parametrize(
        ("descriptor", "location"),
        [
            ({"git": ["diff"]}, ("git",)),
            ({"git": "diff", "revision": "HEAD", "staged": 1}, ("staged",)),
            ({"git": "untracked", "properties": {"label": 3}}, ("properties", "label")),
        ],
    )
    def test_reports_the_original_field(self, descriptor: dict[str, object], location: tuple[str, ...]) -> None:
        with pytest.raises(pydantic.ValidationError) as failure:
            parse_git_input(descriptor)

        (error,) = failure.value.errors()
        assert error["loc"] == location


class TestGitDiffInput:
    @pytest.mark.parametrize("revision", ["HEAD", "HEAD~2", "HEAD^", "refs/heads/main", "feature/name"])
    @pytest.mark.parametrize("staged", [False, True])
    def test_selection__preserves_the_revision_and_staged_flag(self, revision: str, staged: bool) -> None:
        descriptor = {"git": "diff", "revision": revision, "staged": staged}
        source = GitDiffInput.model_validate(descriptor)

        assert source.selection() == GitSelection.diff(GitRevision(revision), staged=staged)

    def test_model_validate__requires_a_revision(self) -> None:
        with pytest.raises(pydantic.ValidationError) as failure:
            GitDiffInput.model_validate({"git": "diff"})

        (error,) = failure.value.errors()
        assert error["loc"] == ("revision",)

    @pytest.mark.parametrize("staged", ["true", 1])
    def test_model_validate__requires_a_boolean_staged_option(self, staged: object) -> None:
        descriptor = {"git": "diff", "revision": "HEAD", "staged": staged}
        with pytest.raises(pydantic.ValidationError) as failure:
            GitDiffInput.model_validate(descriptor)

        (error,) = failure.value.errors()
        assert error["loc"] == ("staged",)

    @pytest.mark.parametrize(
        "revision",
        [
            False,
            1,
            None,
            "",
            " ",
            "--stat",
            "^main",
            "a..b",
            "a...b",
            "HEAD^!",
            "HEAD^@",
            "HEAD^-2",
            "bad\x00revision",
        ],
    )
    def test_validate_revision__rejects_invalid_revisions_and_ranges(self, revision: object) -> None:
        with pytest.raises(pydantic.ValidationError) as failure:
            GitDiffInput.model_validate({"git": "diff", "revision": revision})

        (error,) = failure.value.errors()
        assert error["loc"] == ("revision",)


class TestGitUntrackedInput:
    def test_selection__selects_untracked_files(self) -> None:
        source = GitUntrackedInput.model_validate({"git": "untracked"})

        assert source.selection() == GitSelection.untracked()

    @pytest.mark.parametrize(("field", "value"), [("revision", "main"), ("staged", False), ("staged", True)])
    def test_model_validate__rejects_diff_options(self, field: str, value: object) -> None:
        with pytest.raises(pydantic.ValidationError) as failure:
            GitUntrackedInput.model_validate({"git": "untracked", field: value})

        (error,) = failure.value.errors()
        assert error["loc"] == (field,)


class TestGitSelection:
    @pytest.mark.parametrize(("staged", "options"), [(False, ()), (True, ("--cached",))])
    def test_load_paths__compares_the_working_tree_or_index_and_parses_literal_names(
        self, mocker: MockerFixture, staged: bool, options: tuple[str, ...]
    ) -> None:
        load = mocker.patch(
            "depmesh.filesets.selections.git.load_command_paths",
            side_effect=lambda command, parse: parse(b"one\ntwo\0@/three\0"),
        )
        selection = GitSelection.diff(GitRevision("HEAD~2"), staged=staged)

        assert selection.load_paths().unwrap() == {"@/one\ntwo", "@/@/three"}
        load.assert_called_once_with(
            ("git", "diff", "--relative", "--name-only", "--no-renames", "-z", *options, "HEAD~2", "--", "."),
            mocker.ANY,
        )

    def test_untracked__uses_standard_exclusions_and_skips_nested_repositories(self, mocker: MockerFixture) -> None:
        load = mocker.patch(
            "depmesh.filesets.selections.git.load_command_paths",
            side_effect=lambda command, parse: parse(b"new file\0nested/\0"),
        )

        assert GitSelection.untracked().load_paths().unwrap() == {"@/new file"}
        load.assert_called_once_with(
            ("git", "ls-files", "--others", "--exclude-standard", "-z", "--", "."), mocker.ANY
        )


class TestParseGitPaths:
    def test_empty_output(self) -> None:
        assert _parse_git_paths(b"").unwrap() == frozenset()

    def test_preserves_literal_names_and_ignores_nested_repository_directories(self) -> None:
        data = "@/literal\0a\rb\nc\0 space \0café\0repo/\0café\0".encode()

        assert _parse_git_paths(data).unwrap() == {"@/@/literal", "@/a\rb\nc", "@/ space ", "@/café"}

    def test_rejects_the_whole_list_on_invalid_utf8(self) -> None:
        (error,) = _parse_git_paths(b"one\ntwo\0bad\xff\0").unwrap_err()

        assert isinstance(error, errors.InvalidPathEncoding)
        assert error.line == 2
        assert isinstance(error.cause, UnicodeDecodeError)

    @pytest.mark.parametrize("path", ["", "../outside", "/absolute", "/", "../outside/"])
    def test_rejects_the_whole_list_on_invalid_paths(self, path: str) -> None:
        assert _parse_git_paths(f"valid\0{path}\0last\0".encode()).unwrap_err() == [
            errors.InvalidSelectedPath(line=2, path=path)
        ]

    def test_rejects_an_unterminated_final_record(self) -> None:
        assert _parse_git_paths(b"first\0last").is_err(errors.InvalidSelectedPath)
