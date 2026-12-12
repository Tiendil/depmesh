from collections.abc import Iterator
from pathlib import Path

import pytest
from llm_tool_cli.cli.errors import InvalidArguments
from llm_tool_cli.config import load_config
from llm_tool_cli.config.project import ProjectConfig, project_config
from llm_tool_cli.core.result import Err
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectConfigPath
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from llm_tool_cli.protocol import Protocol
from pytest_mock import MockerFixture

from depmesh.discovery.errors import UnknownRelationFilter
from depmesh.domain.entities import ArtifactId, Dependency, RelationId
from depmesh.protocol.cells import DependenciesCell
from depmesh.runtime import commands
from depmesh.workspace import Config, Workspace, construct_workspace


@pytest.fixture
def project(tmp_path: Path) -> PathInput:
    (tmp_path / "depmesh.toml").write_text(
        """version = 2
[[relations]]
id = "tests"
reverse_id = "tested_by"
description = "Related tests."
reverse_description = "Tested modules."

[[relations]]
id = "docs"
reverse_id = "docs_for"

[filesets]
readme = "@/README.md"
shared_test = "@/tests/shared.py"

[filesets.code]
files = { glob = "@/src/{*module}.py" }
properties = { module = "{module}" }

[filesets.named_tests]
files = { glob = "@/tests/{*module}.py" }
properties = { module = "{module}" }

[[rules]]
relation = "tests"
source = { fileset = "code", properties = { module = "$M" } }
target = { fileset = "named_tests", properties = { module = "$M" } }

[[rules]]
relation = "tests"
source = "code"
target = "shared_test"

[[rules]]
relation = "docs"
source = "code"
target = "readme"
""",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    for path in ("README.md", "tests/a.py", "tests/b.py", "tests/shared.py"):
        (tmp_path / path).touch()
    return PathInput(tmp_path)


@pytest.fixture
def workspace(project: PathInput) -> Iterator[Workspace]:
    path = ProjectConfigPath(project / "depmesh.toml")
    config = load_config(path, Config).unwrap()
    with project_config.scope(ProjectConfig(config_path=path)):
        yield construct_workspace(config)


class TestDependencies:
    def test_merges_inputs_into_complete_cell_without_cli(
        self,
        collected_output: CollectingEmitter,
        project: PathInput,
        workspace: Workspace,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        cwd = project / "src"
        cwd.mkdir()

        commands.dependencies(
            [ArtifactId("b.py"), ArtifactId("@/src/a.py"), ArtifactId("./a.py")],
            [],
            workspace=workspace,
            cwd=PathInput(cwd),
        ).unwrap()
        cell = collected_output.cells[-1]
        assert isinstance(cell, DependenciesCell)

        assert cell.result.dependencies == (
            Dependency(relation=RelationId("docs"), dependency=ArtifactId("@/README.md")),
            Dependency(relation=RelationId("tests"), dependency=ArtifactId("@/tests/a.py")),
            Dependency(relation=RelationId("tests"), dependency=ArtifactId("@/tests/b.py")),
            Dependency(relation=RelationId("tests"), dependency=ArtifactId("@/tests/shared.py")),
        )
        assert {relation.id: relation.description for relation in cell.relations} == {
            "tests": "Related tests.",
            "tested_by": "Tested modules.",
            "docs": None,
            "docs_for": None,
        }
        assert capsys.readouterr() == ("", "")

    def test_filters_relations(
        self, collected_output: CollectingEmitter, project: PathInput, workspace: Workspace
    ) -> None:
        commands.dependencies(
            [ArtifactId("@/src/a.py")], [RelationId("docs"), RelationId("docs")], workspace=workspace, cwd=project
        ).unwrap()
        cell = collected_output.cells[-1]
        assert isinstance(cell, DependenciesCell)

        assert cell.result.dependencies == (
            Dependency(relation=RelationId("docs"), dependency=ArtifactId("@/README.md")),
        )

    @pytest.mark.parametrize("artifacts", [[], [ArtifactId("@/unmatched")]])
    def test_empty_result(
        self,
        collected_output: CollectingEmitter,
        project: PathInput,
        workspace: Workspace,
        artifacts: list[ArtifactId],
    ) -> None:
        commands.dependencies(artifacts, [], workspace=workspace, cwd=project).unwrap()
        cell = collected_output.cells[-1]
        assert isinstance(cell, DependenciesCell)

        assert cell.result.dependencies == ()
        assert cell.render(Protocol.automation) == []

    def test_unknown_relation_precedes_input_validation(
        self, collected_output: CollectingEmitter, project: PathInput, workspace: Workspace
    ) -> None:
        assert commands.dependencies(
            [ArtifactId("@/../outside")], [RelationId("unknown")], workspace=workspace, cwd=project
        ).unwrap_err() == [UnknownRelationFilter(relation=RelationId("unknown"))]

    def test_invalid_input_becomes_argument_error(
        self, collected_output: CollectingEmitter, project: PathInput, workspace: Workspace
    ) -> None:
        failures = commands.dependencies(
            [ArtifactId("@/../outside")], [], workspace=workspace, cwd=project
        ).unwrap_err()

        assert len(failures) == 1
        assert isinstance(failures[0], InvalidArguments)

    def test_resolution_failure_is_preserved(
        self, collected_output: CollectingEmitter, project: PathInput, workspace: Workspace, mocker: MockerFixture
    ) -> None:
        error = PathResolutionFailed(path=str(project), reason="denied")
        mocker.patch.object(commands, "resolve_project_root", return_value=Err([error]))

        assert commands.dependencies([ArtifactId("@/a")], [], workspace=workspace, cwd=project).unwrap_err() == [error]

    def test_input_resolution_failure_is_preserved(
        self, collected_output: CollectingEmitter, project: PathInput, workspace: Workspace, mocker: MockerFixture
    ) -> None:
        error = PathResolutionFailed(path="~/a.py", reason="home unavailable")
        mocker.patch.object(commands, "normalize_input_artifacts", return_value=Err([error]))

        assert commands.dependencies([ArtifactId("~/a.py")], [], workspace=workspace, cwd=project).unwrap_err() == [
            error
        ]

    def test_query_failure_is_not_an_argument_error(
        self, collected_output: CollectingEmitter, project: PathInput, workspace: Workspace, mocker: MockerFixture
    ) -> None:
        error = InvalidProjectPath(path="@/../dependency")
        mocker.patch.object(commands, "query_fileset_dependencies", return_value=Err([error]))

        assert commands.dependencies(
            [ArtifactId("@/src/a.py")], [], workspace=workspace, cwd=project
        ).unwrap_err() == [error]


class TestRelations:
    def test_returns_ordered_cells(
        self, collected_output: CollectingEmitter, workspace: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        commands.relations(workspace=workspace).unwrap()
        cells = collected_output.cells

        assert [cell.model_dump()["meta"] for cell in cells] == [
            {"type": "relation", "relation": "docs"},
            {"type": "relation", "relation": "docs_for"},
            {"type": "relation", "relation": "tested_by"},
            {"type": "relation", "relation": "tests"},
        ]
        assert [cell.model_dump()["content"] for cell in cells] == [None, None, "Tested modules.", "Related tests."]
        assert capsys.readouterr() == ("", "")

    def test_empty_configuration(self, collected_output: CollectingEmitter) -> None:
        workspace = construct_workspace(Config(version=2))

        commands.relations(workspace=workspace).unwrap()
        assert collected_output.cells == []


class TestListFilesets:
    def test_catalog_lists_ordered_definitions(
        self, collected_output: CollectingEmitter, workspace: Workspace
    ) -> None:
        commands.list_filesets(workspace=workspace).unwrap()

        assert [cell.model_dump()["meta"] for cell in collected_output.cells] == [
            {"type": "fileset", "fileset": "code", "properties": ["module={module}"]},
            {"type": "fileset", "fileset": "named_tests", "properties": ["module={module}"]},
            {"type": "fileset", "fileset": "readme", "properties": []},
            {"type": "fileset", "fileset": "shared_test", "properties": []},
        ]

    def test_empty_catalog(self, collected_output: CollectingEmitter) -> None:
        workspace = construct_workspace(Config(version=2))

        commands.list_filesets(workspace=workspace).unwrap()

        assert collected_output.cells == []


class TestInspectFilesetMemberships:
    def test_memberships_use_sorted_distinct_paths(
        self, collected_output: CollectingEmitter, project: PathInput, workspace: Workspace
    ) -> None:
        artifacts = [
            ArtifactId("@/tests/shared.py"),
            ArtifactId("src/b.py"),
            ArtifactId(str(project / "src/b.py")),
            ArtifactId("@/src/a.py"),
        ]

        commands.inspect_fileset_memberships(artifacts, workspace=workspace, cwd=project).unwrap()

        assert [cell.model_dump()["meta"] for cell in collected_output.cells] == [
            {
                "type": "fileset_membership",
                "fileset": "code",
                "artifact": "@/src/a.py",
                "properties": ["module=a"],
            },
            {
                "type": "fileset_membership",
                "fileset": "code",
                "artifact": "@/src/b.py",
                "properties": ["module=b"],
            },
            {
                "type": "fileset_membership",
                "fileset": "named_tests",
                "artifact": "@/tests/shared.py",
                "properties": ["module=shared"],
            },
            {
                "type": "fileset_membership",
                "fileset": "shared_test",
                "artifact": "@/tests/shared.py",
                "properties": [],
            },
        ]

    def test_directory_has_no_memberships(
        self, collected_output: CollectingEmitter, project: PathInput, workspace: Workspace
    ) -> None:
        (project / "src/folder.py").mkdir(parents=True)

        commands.inspect_fileset_memberships(
            [ArtifactId("@/src/folder.py")], workspace=workspace, cwd=project
        ).unwrap()

        assert collected_output.cells == []

    def test_invalid_input_becomes_argument_error(
        self, collected_output: CollectingEmitter, project: PathInput, workspace: Workspace
    ) -> None:
        failures = commands.inspect_fileset_memberships(
            [ArtifactId("@/../outside")], workspace=workspace, cwd=project
        ).unwrap_err()

        assert failures == [InvalidArguments(reason=InvalidProjectPath(path="@/../outside").format_message())]
        assert collected_output.cells == []
