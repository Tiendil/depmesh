"""Select paths from a Git diff or the untracked files in the working tree."""

from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Literal, Self

import pydantic
from llm_tool_cli.core.result import Err, Ok
from llm_tool_cli.paths import ProjectPathId, is_project_path_id
from pydantic_core import InitErrorDetails

from depmesh.filesets import errors
from depmesh.filesets.entities import GitRevision
from depmesh.filesets.selections.base import FilesetDescriptor, SourceSelection
from depmesh.filesets.sources import SourceResult, load_command_paths


class GitSelection(SourceSelection):
    """Run a Git operation that returns NUL-delimited paths below the configuration root."""

    arguments: tuple[str, ...]

    @classmethod
    def diff(cls, revision: GitRevision, *, staged: bool) -> Self:
        """Compare a revision with the working tree or index."""
        # Report renames as deletion and addition so both paths can match independently.
        options = ("--cached",) if staged else ()
        return cls(
            arguments=("diff", "--relative", "--name-only", "--no-renames", "-z", *options, revision, "--", ".")
        )

    @classmethod
    def untracked(cls) -> Self:
        """Select untracked files outside Git's standard exclusions."""
        return cls(arguments=("ls-files", "--others", "--exclude-standard", "-z", "--", "."))

    def load_paths(self) -> SourceResult:
        return load_command_paths(("git", *self.arguments), _parse_git_paths)


class _GitOperation(StrEnum):
    diff = "diff"
    untracked = "untracked"


class GitDiffInput(FilesetDescriptor):
    git: Literal[_GitOperation.diff]
    revision: Annotated[GitRevision, pydantic.Strict()]
    staged: pydantic.StrictBool = False

    @pydantic.field_validator("revision")
    @classmethod
    def validate_revision(cls, value: GitRevision) -> GitRevision:
        if (
            not value.strip()
            or value.startswith(("-", "^"))
            or any(token in value for token in ("..", "^!", "^@", "^-", "\0"))
        ):
            raise ValueError("Expected one Git revision, such as main or HEAD")
        return value

    def selection(self) -> GitSelection:
        return GitSelection.diff(self.revision, staged=self.staged)


class GitUntrackedInput(FilesetDescriptor):
    git: Literal[_GitOperation.untracked]

    def selection(self) -> GitSelection:
        return GitSelection.untracked()


GitInput = Annotated[GitDiffInput | GitUntrackedInput, pydantic.Field(discriminator="git")]
_git_input: pydantic.TypeAdapter[GitInput] = pydantic.TypeAdapter(GitInput)


def parse_git_input(value: Mapping[str, object]) -> GitInput:
    """Keep the original TOML field locations when Pydantic adds a union tag."""
    try:
        return _git_input.validate_python(value)
    except pydantic.ValidationError as error:
        issues = error.errors(include_url=False)
        if issues[0]["type"] == "union_tag_invalid":
            expected = " or ".join(repr(operation.value) for operation in _GitOperation)
            raise pydantic.ValidationError.from_exception_data(
                "Git fileset",
                [{"type": "enum", "loc": ("git",), "input": value["git"], "ctx": {"expected": expected}}],
            ) from error
        details = []
        for issue in issues:
            detail = InitErrorDetails(type=issue["type"], loc=issue["loc"][1:], input=issue["input"])
            if "ctx" in issue:
                detail["ctx"] = issue["ctx"]
            details.append(detail)
        raise pydantic.ValidationError.from_exception_data("Git fileset", details) from error


def _parse_git_paths(data: bytes) -> SourceResult:
    """Git returns literal root-relative names separated by NUL, including names starting with @/."""
    paths: set[ProjectPathId] = set()
    records = data.split(b"\0")
    for number, item in enumerate(records, start=1):
        if number == len(records) and not item:
            break
        try:
            path = item.decode("utf-8")
        except UnicodeDecodeError as error:
            return Err([errors.InvalidPathEncoding(line=number).with_cause(error)])
        identity = f"@/{path.removesuffix('/')}"
        if number == len(records) or identity == "@/" or not is_project_path_id(identity):
            return Err([errors.InvalidSelectedPath(line=number, path=path)])
        # Git can report an untracked nested repository as a directory.
        if not path.endswith("/"):
            paths.add(ProjectPathId(identity))
    return Ok(frozenset(paths))
