import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from llm_tool_cli.cli.errors import InvalidArguments
from llm_tool_cli.config import load_config
from llm_tool_cli.config.project import ProjectConfig, project_config
from llm_tool_cli.core.entities import ToolName
from llm_tool_cli.core.result import Err
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectConfigPath
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from llm_tool_cli.protocol import Protocol
from llm_tool_cli.protocol.output_cells.base import RenderContext
from pytest_mock import MockerFixture

from depmesh.discovery.errors import UnknownRelationFilter
from depmesh.domain.entities import ArtifactId, Dependency, FileState, RelationId
from depmesh.filesets import FilesetDefinition, GlobSelection
from depmesh.protocol.cells import DependenciesCell
from depmesh.runtime import commands
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace


@pytest.fixture
def project(tmp_path: Path) -> PathInput:
    (tmp_path / "depmesh.toml").write_text(
        """version = 2
[relations.tests]
reverse_id = "tested_by"
description = "Related tests."
reverse_description = "Tested modules."
rules = [
    "code[module=$M] => named_tests[module=$M]",
    "code => shared_test",
]

[relations.docs]
reverse_id = "docs_for"
rules = ["code => readme"]

[filesets]
readme = "@/README.md"
shared_test = "@/tests/shared.py"

[filesets.code]
files = "@/src/{*module}.py"
properties = { module = "{module}" }

[filesets.named_tests]
files = "@/tests/{*module}.py"
properties = { module = "{module}" }
""",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    for path in ("README.md", "tests/a.py", "tests/b.py"):
        (tmp_path / path).touch()
    return PathInput(tmp_path)


@pytest.fixture
def workspace_scope(project: PathInput) -> Iterator[None]:
    path = ProjectConfigPath(project / "depmesh.toml")
    config = load_config(path, Config).unwrap()
    validate_declarations(config).unwrap()
    with project_config.scope(ProjectConfig(config_path=path)), workspace.scope(construct_workspace(config)):
        yield


@pytest.mark.usefixtures("workspace_scope")
class TestDependencies:
    def test_merges_inputs_into_complete_cell_without_cli(
        self,
        collected_output: CollectingEmitter,
        project: PathInput,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        cwd = project / "src"
        cwd.mkdir()

        commands.dependencies(
            [ArtifactId("b.py"), ArtifactId("@/src/a.py"), ArtifactId("./a.py")],
            [],
            cwd=PathInput(cwd),
        ).unwrap()
        cell = collected_output.cells[-1]
        assert isinstance(cell, DependenciesCell)

        assert cell.result.dependencies == (
            Dependency(relation=RelationId("docs"), artifact=ArtifactId("@/README.md"), state=FileState.present),
            Dependency(relation=RelationId("tests"), artifact=ArtifactId("@/tests/a.py"), state=FileState.present),
            Dependency(relation=RelationId("tests"), artifact=ArtifactId("@/tests/b.py"), state=FileState.present),
            Dependency(
                relation=RelationId("tests"), artifact=ArtifactId("@/tests/shared.py"), state=FileState.missing
            ),
        )
        assert {direction.id: direction.description for direction in cell.directions} == {
            "tests": "Related tests.",
            "tested_by": "Tested modules.",
            "docs": None,
            "docs_for": None,
        }
        assert capsys.readouterr() == ("", "")

    def test_discovers_shared_fileset_once_per_invocation(
        self, collected_output: CollectingEmitter, project: PathInput, mocker: MockerFixture
    ) -> None:
        artifacts = [ArtifactId("@/src/a.py"), ArtifactId("@/src/new.py")]
        discover = mocker.spy(GlobSelection, "discover_matches")

        commands.dependencies(artifacts, [RelationId("tests")], cwd=project).unwrap()
        assert discover.call_count == 1

        (project / "tests/new.py").touch()
        commands.dependencies(artifacts, [RelationId("tests")], cwd=project).unwrap()

        assert discover.call_count == 2
        initial, updated = collected_output.cells
        assert isinstance(initial, DependenciesCell)
        assert isinstance(updated, DependenciesCell)
        new_test = Dependency(
            relation=RelationId("tests"), artifact=ArtifactId("@/tests/new.py"), state=FileState.present
        )
        assert new_test not in initial.result.dependencies
        assert new_test in updated.result.dependencies

    def test_filters_relations(self, collected_output: CollectingEmitter, project: PathInput) -> None:
        commands.dependencies(
            [ArtifactId("@/src/a.py")], [RelationId("docs"), RelationId("docs")], cwd=project
        ).unwrap()
        cell = collected_output.cells[-1]
        assert isinstance(cell, DependenciesCell)

        assert cell.result.dependencies == (
            Dependency(relation=RelationId("docs"), artifact=ArtifactId("@/README.md"), state=FileState.present),
        )

    @pytest.mark.parametrize("artifacts", [[], [ArtifactId("@/unmatched")]])
    def test_empty_result(
        self,
        collected_output: CollectingEmitter,
        project: PathInput,
        artifacts: list[ArtifactId],
    ) -> None:
        commands.dependencies(artifacts, [], cwd=project).unwrap()
        cell = collected_output.cells[-1]
        assert isinstance(cell, DependenciesCell)

        assert cell.result.dependencies == ()
        assert cell.render(Protocol.automation) == []

    def test_unknown_relation_precedes_input_validation(self, project: PathInput) -> None:
        failures = commands.dependencies(
            [ArtifactId("@/../outside")], [RelationId("unknown")], cwd=project
        ).unwrap_err()

        assert failures == [UnknownRelationFilter(relation=RelationId("unknown"))]

    def test_invalid_input_becomes_argument_error(self, project: PathInput) -> None:
        failures = commands.dependencies([ArtifactId("@/../outside")], [], cwd=project).unwrap_err()

        assert len(failures) == 1
        assert isinstance(failures[0], InvalidArguments)

    def test_resolution_failure_is_preserved(self, project: PathInput, mocker: MockerFixture) -> None:
        error = PathResolutionFailed(path=str(project), reason="denied")
        mocker.patch.object(commands, "resolve_project_root", return_value=Err([error]))

        assert commands.dependencies([ArtifactId("@/a")], [], cwd=project).unwrap_err() == [error]

    def test_input_resolution_failure_is_preserved(self, project: PathInput, mocker: MockerFixture) -> None:
        error = PathResolutionFailed(path="~/a.py", reason="home unavailable")
        mocker.patch.object(commands, "normalize_input_artifacts", return_value=Err([error]))

        assert commands.dependencies([ArtifactId("~/a.py")], [], cwd=project).unwrap_err() == [error]

    def test_query_failure_is_not_an_argument_error(self, project: PathInput, mocker: MockerFixture) -> None:
        error = InvalidProjectPath(path="@/../dependency")
        mocker.patch.object(commands, "query_fileset_dependencies", return_value=Err([error]))

        assert commands.dependencies([ArtifactId("@/src/a.py")], [], cwd=project).unwrap_err() == [error]


class TestRelations:
    @pytest.mark.usefixtures("workspace_scope")
    def test_returns_ordered_cells(
        self, collected_output: CollectingEmitter, capsys: pytest.CaptureFixture[str]
    ) -> None:
        commands.relations().unwrap()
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
        with workspace.scope(construct_workspace(Config(version=2))):
            commands.relations().unwrap()

        assert collected_output.cells == []


class TestListFilesets:
    @pytest.mark.usefixtures("workspace_scope")
    def test_catalog_lists_ordered_definitions(self, collected_output: CollectingEmitter) -> None:
        commands.list_filesets().unwrap()

        assert [cell.model_dump()["meta"] for cell in collected_output.cells] == [
            {"type": "fileset", "fileset": "code", "properties": ["module={module}"]},
            {"type": "fileset", "fileset": "named_tests", "properties": ["module={module}"]},
            {"type": "fileset", "fileset": "readme", "properties": []},
            {"type": "fileset", "fileset": "shared_test", "properties": []},
        ]

    def test_empty_catalog(self, collected_output: CollectingEmitter) -> None:
        with workspace.scope(construct_workspace(Config(version=2))):
            commands.list_filesets().unwrap()

        assert collected_output.cells == []


@pytest.mark.usefixtures("workspace_scope")
class TestInspectFilesetMemberships:
    def test_shares_matches_only_within_one_inspection(
        self, collected_output: CollectingEmitter, project: PathInput, mocker: MockerFixture
    ) -> None:
        evaluate = mocker.spy(FilesetDefinition, "match_steps")
        for path in ("@/a.py", "@/b.py"):
            config = Config.model_validate({"version": 2, "filesets": {"base": path, "alias": "base"}})
            validate_declarations(config).unwrap()
            with workspace.scope(construct_workspace(config)):
                commands.inspect_fileset_memberships([ArtifactId("@/a.py")], cwd=project).unwrap()

            assert evaluate.call_count == 2
            evaluate.reset_mock()
            assert len(collected_output.cells) == 1

    def test_memberships_use_sorted_distinct_paths(
        self, collected_output: CollectingEmitter, project: PathInput
    ) -> None:
        artifacts = [
            ArtifactId("@/tests/shared.py"),
            ArtifactId("src/b.py"),
            ArtifactId(str(project / "src/b.py")),
            ArtifactId("@/src/a.py"),
            ArtifactId("@/unmatched.txt"),
        ]
        (project / "src").mkdir()
        (project / "src/b.py").touch()

        commands.inspect_fileset_memberships(artifacts, cwd=project).unwrap()

        context = RenderContext(index=0, total=1, tool_name=ToolName("depmesh"))
        records = [
            json.loads(item.render(context))
            for cell in collected_output.cells
            for item in cell.render(Protocol.automation)
        ]
        assert [(record["artifact"], record["state"], record["memberships"]) for record in records] == [
            ("@/src/a.py", "missing", {"code": {"module": "a"}}),
            ("@/src/b.py", "present", {"code": {"module": "b"}}),
            ("@/tests/shared.py", "missing", {"named_tests": {"module": "shared"}, "shared_test": {}}),
        ]

    def test_directory_has_no_memberships(self, collected_output: CollectingEmitter, project: PathInput) -> None:
        (project / "src/folder.py").mkdir(parents=True)

        commands.inspect_fileset_memberships([ArtifactId("@/src/folder.py")], cwd=project).unwrap()

        assert collected_output.cells == []

    def test_invalid_input_becomes_argument_error(
        self, collected_output: CollectingEmitter, project: PathInput
    ) -> None:
        failures = commands.inspect_fileset_memberships([ArtifactId("@/../outside")], cwd=project).unwrap_err()

        assert failures == [InvalidArguments(reason=InvalidProjectPath(path="@/../outside").format_message())]
        assert collected_output.cells == []
