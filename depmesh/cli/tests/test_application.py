from __future__ import annotations

import json
import os
import re
import shlex
import subprocess  # noqa: S404
import sys
import time
import tomllib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from importlib import metadata, resources
from io import BytesIO, TextIOWrapper
from pathlib import Path

import click
import pytest
from click.testing import CliRunner
from llm_tool_cli.cli import errors as cli_errors
from llm_tool_cli.config import errors as config_errors
from llm_tool_cli.config.project import ProjectConfig, project_config
from llm_tool_cli.config.runtime import RuntimeConfig, runtime_config
from llm_tool_cli.core import errors as shared_errors
from llm_tool_cli.core import settings
from llm_tool_cli.core.errors import EnvironmentErrors
from llm_tool_cli.core.result import Err, Result, UnwrapErrError, UnwrapError
from llm_tool_cli.output import StreamOutputEmitter
from llm_tool_cli.paths import CacheRootPath, PathInput, ProjectConfigPath, resolve_project_root
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from llm_tool_cli.protocol import Protocol
from llm_tool_cli.protocol.tests.helpers import assert_error_cells, cell_payloads
from llm_tool_cli.tool_cache import ToolCache
from llm_tool_cli.tool_cache.errors import LockTimeout
from pytest_mock import MockerFixture

from depmesh.check_records.errors import RecordNotCurrent, StatusNotAllowed
from depmesh.checks.entities import (
    ActionRequestId,
    CheckContext,
    CheckName,
    CheckStatus,
    PairSelectionPolicy,
    RecordField,
    RecordId,
    RecordSelection,
)
from depmesh.checks.errors import (
    UnknownCheck,
    UnknownRelationFilter,
)
from depmesh.cli.application import (
    _read_file_list,
    _read_report,
    _record_fields,
    _record_selection,
    _report_value,
    _validate_config,
    initialize_settings,
    main,
)
from depmesh.cli.errors import FileListReadFailed, ReportReadFailed
from depmesh.core import errors as core_errors
from depmesh.discovery import errors as discovery_errors
from depmesh.domain.entities import FilesetName, RelationId
from depmesh.filesets import FilesetCache, fileset_cache
from depmesh.filesets.errors import (
    FilesetCommandFailed,
    InvalidPathEncoding,
    InvalidSelectedPath,
    UnknownFilesetArgument,
)
from depmesh.processing.tests.helpers import fake_codex
from depmesh.runtime import commands
from depmesh.skills.entities import SkillDocument
from depmesh.storage import Storage, known_pairs, record_context, storage
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace

STATUS_TABLE = 'statuses = { passed = "Passed.", failed = "Failed.", pending = "No result yet." }'
CHECK_STATUSES = STATUS_TABLE + """
processors.assess.kind = "action_request"
processors.assess.input = ["pending"]
processors.assess.output = ["passed", "failed"]
processors.assess.text = "Review {check} {record_id} for {source} and {target}."
"""


def normalize_cell_ids(text: str) -> str:
    return re.sub(
        r"(?m)^(--DEPMESH-CELL )[A-Za-z0-9_-]{22}( BEGIN--| END--)$",
        r"\1<id>\2",
        text,
    )


def json_lines(text: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in text.splitlines()]


def read_skill_fixture(document: SkillDocument) -> str:
    fixture = resources.files("depmesh.skills").joinpath("fixtures", f"{document}.md")
    return fixture.read_text(encoding="utf-8")


def touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")


def write_project(tmp_path: Path) -> None:
    touch(tmp_path / "src/a.py")
    touch(tmp_path / "src/b.py")
    touch(tmp_path / "tests/test_a.py")
    touch(tmp_path / "tests/test_b.py")
    (tmp_path / "depmesh.toml").write_text(
        """version = 3
[relations.tests]
reverse_id = "tested_by"
description = "Tests related to the input artifacts."
reverse_description = "Artifacts tested by the input artifacts."
rules = ["sources[module=$M] => tests[module=$M]"]

[filesets.sources]
files = "@/src/{*module}.py"
properties = { module = "{module}" }

[filesets.tests]
files = "@/tests/test_{*module}.py"
properties = { module = "{module}" }
""",
        encoding="utf-8",
    )


@pytest.fixture(params=["bare", "scoped"])
def deep_reference_config(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    touch(tmp_path / "source.py")
    constraint = "[identity=$P]" if request.param == "scoped" else ""
    links = "\n".join(f'f{i} = "f{i + 1}{constraint}"' for i in range(250))
    path = tmp_path / "depmesh.toml"
    path.write_text(
        f"""version = 3
[relations.links]
reverse_id = "linked_by"
rules = ["source => f0"]

[filesets]
source = "@/source.py"
{links}
f250 = "@/future.py & @/f*.py"
""",
        encoding="utf-8",
    )
    return path


class SharedFailure(shared_errors.EnvironmentError):
    code: str = "shared_failure"
    context: str


class ProjectFailure(core_errors.EnvironmentError):
    code: str = "project_failure"
    context: str


class TestInitializeSettings:
    def test_registers_declaration_validation_on_repeated_initialization(self) -> None:
        initialize_settings()

        config = settings.static_config.get()
        assert config.tool_name == "depmesh"
        assert config.config_filename == "depmesh.toml"
        assert config.config_validator is not None


class TestValidateConfig:
    def test_accepts_valid_configuration(self) -> None:
        assert _validate_config(Config(version=3)).unwrap() is None

    def test_preserves_declaration_error_and_scope(self) -> None:
        config = Config.model_validate({"version": 3, "relations": {"links": {"reverse_id": "links"}}})

        assert _validate_config(config).unwrap_err() == [
            discovery_errors.DuplicateRelationId(relation=RelationId("links"), scope=("relation `links`",))
        ]


class TestCommandContext:
    @pytest.mark.parametrize("command", ["scan", "process", "summary", "query", "mark", "delete"])
    def test_check_commands_reject_mode(self, cli: click.Command, command: str) -> None:
        result = CliRunner().invoke(cli, ["checks", command, "--context", "test", "--mode", "default"])

        assert result.exit_code == 2
        assert not result.stdout
        assert "--mode" in result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            ["scan"],
            ["process", "--all", "--match", "source", "--files-from", "-"],
            ["summary", "--match", "source", "--files-from", "-"],
            ["query", "--match", "target", "--files-from", "-"],
            ["mark", "passed", "--all", "--report", "-"],
            ["delete", "--all"],
            ["delete", "--unconfigured"],
        ],
    )
    @pytest.mark.parametrize(
        "contexts",
        [[], ["--context", ""], ["--context", "test", "--context", "test"]],
        ids=["missing", "empty", "repeated"],
    )
    def test_checks_require_one_nonempty_context_before_reading_input(
        self, cli: click.Command, tmp_path: Path, command: list[str], contexts: list[str]
    ) -> None:
        write_project(tmp_path)
        options = ["--config", str(tmp_path / "depmesh.toml"), "--cache-dir", str(tmp_path / "cache")]

        result = CliRunner().invoke(cli, [*options, "-p", "automation", "checks", *command, *contexts], input=b"\xff")

        if not contexts:
            assert result.exit_code == 2
            assert not result.stdout
            assert "--context" in result.stderr
        else:
            assert result.exit_code == 1
            assert not result.stderr
            (error,) = cell_payloads(json_lines(result.stdout))
            assert error["code"] == "invalid_arguments"
            assert "--context" in str(error["content"])
        assert not (tmp_path / "cache").exists()

    @pytest.mark.parametrize(
        "arguments",
        [
            ["dependencies", "@/src/a.py"],
            ["relations"],
            ["filesets", "list"],
            ["filesets", "members", "sources"],
            ["filesets", "inspect", "@/src/a.py"],
            ["checks", "scan", "--context", "test"],
            ["checks", "process", "--context", "test", "--all"],
            ["checks", "summary", "--context", "test"],
            ["checks", "query", "--context", "test"],
            ["checks", "mark", "--context", "test", "pending", "--all"],
            ["checks", "delete", "--context", "test", "--all"],
            ["context", "list"],
            ["context", "delete", "test"],
            ["cache", "clean"],
            ["cache", "clean", "--global"],
            ["cache", "clean", "--all"],
            ["init"],
            ["skill"],
            ["version"],
        ],
    )
    def test_configuration_lifetimes_through_output(
        self, cli: click.Command, mocker: MockerFixture, tmp_path: Path, arguments: list[str]
    ) -> None:
        path = tmp_path / "depmesh.toml"
        cache_dir = tmp_path / "cache"
        command = arguments[0]
        uses_workspace = command in ("dependencies", "relations", "filesets", "checks")
        uses_storage = uses_workspace or command == "context"
        uses_context = command == "checks" or arguments[:2] == ["context", "delete"]
        uses_project = uses_storage or command == "init" or arguments == ["cache", "clean"]
        if uses_workspace:
            write_project(tmp_path)
        elif command == "context" or arguments == ["cache", "clean"]:
            path.write_bytes(b"\xff")
        observed: list[ProjectConfig | None] = []
        write = StreamOutputEmitter.flush

        def observe(emitter: StreamOutputEmitter) -> None:
            assert settings.static_config.get().tool_name == "depmesh"
            assert runtime_config.get().protocol == Protocol.automation
            assert runtime_config.get().cache_dir == cache_dir
            observed.append(project_config.get() if project_config.is_set() else None)
            assert fileset_cache.is_set() == uses_workspace
            assert storage.is_set() == uses_storage
            assert record_context.is_set() == uses_context
            if uses_context:
                assert record_context.get() == CheckContext("test")
            if uses_workspace:
                assert tuple(sorted(workspace.get().catalog.definitions)) == ("sources", "tests")
            else:
                assert not workspace.is_set()
            write(emitter)

        mocker.patch.object(StreamOutputEmitter, "flush", autospec=True, side_effect=observe)
        options = ["--config", str(path), "--cache-dir", str(cache_dir), "-p", "automation"]
        previous = RuntimeConfig(protocol=Protocol.llm, cache_dir=CacheRootPath(tmp_path / "previous-cache"))
        with runtime_config.scope(previous):
            result = CliRunner().invoke(cli, [*options, *arguments])
            assert runtime_config.get() == previous

        assert result.exit_code == 0, result.exception
        expected = ProjectConfig(config_path=ProjectConfigPath(path)) if uses_project else None
        assert observed == [expected]
        assert not project_config.is_set()
        assert not workspace.is_set()
        assert not fileset_cache.is_set()
        assert not storage.is_set()
        assert not record_context.is_set()
        if command != "context":
            assert not cache_dir.exists()

    def test_scan_holds_storage_through_output_and_releases_it_after_success_or_failure(
        self, cli: click.Command, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        write_project(tmp_path)
        path = tmp_path / "depmesh.toml"
        with path.open("a", encoding="utf-8") as config:
            config.write(f'\n[checks.audit]\nrelation = "tests"\n{CHECK_STATUSES}\n')
        cache = ToolCache(root=CacheRootPath(tmp_path / "cache"), timeout=0)
        options = ["--config", str(path), "--cache-dir", str(cache.root), "-p", "automation"]
        arguments = [*options, "checks", "scan", "--context", "test"]
        observed: list[Storage] = []
        flush = StreamOutputEmitter.flush

        def observe(emitter: StreamOutputEmitter) -> None:
            observed.append(storage.get())
            assert pool.submit(cache.clean_all).result().is_err(LockTimeout)
            known_pairs(CheckName("audit"), paths=None).unwrap()
            flush(emitter)

        mocker.patch.object(StreamOutputEmitter, "flush", autospec=True, side_effect=observe)
        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            closing(Storage()) as previous,
            storage.scope(previous),
            record_context.scope(CheckContext("previous")),
        ):
            successful = CliRunner().invoke(cli, arguments)
            assert successful.exit_code == 0, successful.exception
            assert storage.get() is previous
            assert record_context.get() == CheckContext("previous")
            assert pool.submit(cache.clean_all).result().unwrap()

            (tmp_path / "src").rename(tmp_path / "sources")
            (tmp_path / "src").symlink_to(tmp_path / "sources")
            failed = CliRunner().invoke(cli, arguments)
            assert failed.exit_code == 3, failed.exception
            assert storage.get() is previous
            assert record_context.get() == CheckContext("previous")
            assert pool.submit(cache.clean_all).result().unwrap()

        first, second = observed
        assert first is not second
        assert first is not previous and second is not previous

    @pytest.mark.parametrize("command", ["relations", "init"])
    def test_project_binding_during_declaration_validation(
        self, cli: click.Command, tmp_path: Path, mocker: MockerFixture, command: str
    ) -> None:
        path = tmp_path / "depmesh.toml"
        if command == "relations":
            write_project(tmp_path)
        previous = ProjectConfig(config_path=ProjectConfigPath(tmp_path / "previous.toml"))
        observed: list[ProjectConfig] = []

        def validate(config: Config) -> Result[None]:
            observed.append(project_config.get())
            return validate_declarations(config)

        mocker.patch("depmesh.cli.application.validate_declarations", side_effect=validate)
        with project_config.scope(previous):
            result = CliRunner().invoke(cli, ["--config", str(path), command])
            assert project_config.get() == previous

        assert result.exit_code == 0, result.exception
        assert observed == [previous if command == "init" else ProjectConfig(config_path=ProjectConfigPath(path))]

    def test_fileset_cache_is_fresh_and_restored_after_each_command(self, cli: click.Command, tmp_path: Path) -> None:
        script = tmp_path / "list.py"
        config = tmp_path / "depmesh.toml"
        command = [sys.executable, script.name]
        config.write_text(f"version = 3\n[filesets.changes]\ncommand = {json.dumps(command)}\n", encoding="utf-8")
        options = ["--config", str(config), "-p", "automation", "filesets", "members", "changes"]

        previous = FilesetCache()
        with fileset_cache.scope(previous):
            for code, exit_code, key, value in [
                ("raise SystemExit(7)", 3, "returncode", 7),
                ("print('one')", 0, "artifact", "@/one"),
                ("print('two')", 0, "artifact", "@/two"),
            ]:
                script.write_text(code, encoding="utf-8")
                result = CliRunner().invoke(cli, options)

                assert result.exit_code == exit_code, result.stdout
                (record,) = cell_payloads(json_lines(result.stdout))
                assert record[key] == value
                assert fileset_cache.get() is previous

    def test_config_failure_precedes_query_validation(self, cli: click.Command, tmp_path: Path) -> None:
        result = CliRunner().invoke(
            cli,
            [
                "--config",
                str(tmp_path / "missing.toml"),
                "-p",
                "automation",
                "dependencies",
                "@/../outside",
                "--relation",
                "unknown",
            ],
        )

        assert result.exit_code == 2
        assert [record["code"] for record in json_lines(result.stdout)] == ["config_not_found"]
        assert not project_config.is_set()

    @pytest.mark.parametrize("command", ["relations", "init"])
    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_declaration_errors_preserve_order_and_suppress_success(
        self, cli: click.Command, tmp_path: Path, mocker: MockerFixture, command: str, protocol: str
    ) -> None:
        config_path = tmp_path / "depmesh.toml"
        text = """version = 3
[filesets]
z = "missing"
a = { files = "@/a.md", properties = { label = "{absent}" } }
[relations.links]
reverse_id = "linked_by"
"""
        if command == "init":
            (tmp_path / "fixtures").mkdir()
            (tmp_path / "fixtures/base_config.toml").write_text(text, encoding="utf-8")
            mocker.patch("llm_tool_cli.config.files.importlib.resources.files", return_value=tmp_path)
        else:
            config_path.write_text(text, encoding="utf-8")

        result = CliRunner().invoke(cli, ["--config", str(config_path), "-p", protocol, command])

        assert result.exit_code == 2
        assert not result.stderr
        assert config_path.read_text(encoding="utf-8") == text
        assert not project_config.is_set()
        assert not workspace.is_set()
        if protocol == "automation":
            first, second = cell_payloads(json_lines(result.stdout))
            assert first == {
                "type": "error",
                "code": "unknown_fileset",
                "fileset": "missing",
                "content": first["content"],
            }
            assert second == {
                "type": "error",
                "code": "invalid_template_binding",
                "binding": "absent",
                "reason": "is not supplied by the selection",
                "content": second["content"],
            }
            first_text, second_text = first["content"], second["content"]
            assert isinstance(first_text, str) and isinstance(second_text, str)
        else:
            assert "Configuration created." not in result.stdout
            assert "operation_succeeded" not in result.stdout
            assert "relation: " not in result.stdout
            assert "kind=relation" not in result.stdout
            marker = "Error: " if protocol == "human" else "kind=error\n"
            _, first_text, second_text = result.stdout.split(marker)
            assert "unknown_fileset" in first_text
            assert "invalid_template_binding" in second_text
        assert first_text.count("Scope: fileset `z`") == 1
        assert first_text.count("Declare the referenced fileset") == 1
        assert second_text.count("Scope: fileset `a` > property `label`") == 1
        assert second_text.count("Reference a binding supplied by the selection") == 1

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    @pytest.mark.parametrize("command, code", [("relations", "config_not_found"), ("init", "config_already_exists")])
    def test_config_path_directory_is_checked_by_configuration_operation(
        self, cli: click.Command, tmp_path: Path, protocol: str, command: str, code: str
    ) -> None:
        result = CliRunner().invoke(cli, ["--config", str(tmp_path), "-p", protocol, command])

        assert result.exit_code == 2
        assert tmp_path.is_dir()
        assert not list(tmp_path.iterdir())
        if protocol == "automation":
            assert not result.stderr
            records = cell_payloads(json_lines(result.stdout))
            assert len(records) == 1
            assert records[0]["type"] == "error"
            assert records[0]["code"] == code
            assert records[0]["path"] == str(tmp_path)
        else:
            assert not result.stderr
            separator = ": " if protocol == "human" else "="
            assert ("Error: " if protocol == "human" else "kind=error\n") in result.stdout
            assert f"code{separator}{code}\n" in result.stdout
            assert f"path{separator}{tmp_path}\n" in result.stdout

    @pytest.mark.parametrize("command", ["skill", "version"])
    def test_config_path_unused_directory_does_not_prevent_execution(
        self, cli: click.Command, tmp_path: Path, command: str
    ) -> None:
        result = CliRunner().invoke(cli, ["--config", str(tmp_path), "-p", "automation", command])

        assert result.exit_code == 0
        assert not result.stderr
        records = cell_payloads(json_lines(result.stdout))
        assert len(records) == 1
        assert records[0]["type"] == command
        assert not list(tmp_path.iterdir())

    def test_config_path_does_not_leak_between_invocations(
        self, cli: click.Command, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        write_project(tmp_path)
        mocker.patch("pathlib.Path.cwd", return_value=tmp_path)
        runner = CliRunner()

        for name in ["first.toml", "second.toml"]:
            result = runner.invoke(cli, ["--config", name, "-p", "automation", "relations"])

            assert result.exit_code == 2
            assert not result.stderr
            record = cell_payloads(json_lines(result.stdout))[0]
            assert record["code"] == "config_not_found"
            assert record["path"] == str(tmp_path / name)

        result = runner.invoke(cli, ["relations"])

        assert result.exit_code == 0
        assert not result.stderr
        assert result.stdout.startswith("relation: tested_by\n")
        assert "relation: tests" in result.stdout

    def test_protocol_defaults_are_selected_for_each_invocation(self, cli: click.Command) -> None:
        invocations = [
            (["skill"], "--DEPMESH-CELL ", "kind=skill\n"),
            (["version"], "version: ", "version: "),
            (["-p", "human", "skill"], "document: usage\n", "# `depmesh` Usage\n"),
            (["skill"], "--DEPMESH-CELL ", "kind=skill\n"),
        ]
        for arguments, prefix, kind in invocations:
            result = CliRunner().invoke(cli, arguments)

            assert result.exit_code == 0
            assert not result.stderr
            assert result.stdout.startswith(prefix)
            assert kind in result.stdout

    @staticmethod
    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    @pytest.mark.parametrize(
        "payload",
        [
            config_errors.Unreadable(path=Path("/config.toml"), reason="denied"),
            (config_errors.Unreadable(path=Path("/config.toml"), reason="denied"),),
            [config_errors.Unreadable(path=Path("/config.toml"), reason="denied"), "unexpected payload"],
        ],
    )
    def test_malformed_unwrap_payload_is_not_rendered_as_expected(
        cli: click.Command,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        mocker: MockerFixture,
        protocol: str,
        payload: object,
    ) -> None:
        config_path = tmp_path / "project" / "depmesh.toml"
        config_path.parent.mkdir()
        config_path.write_text("version = 3\n", encoding="utf-8")
        cwd = tmp_path / "outside"
        cwd.mkdir()
        monkeypatch.chdir(cwd)

        failure = UnwrapError(error=[])
        failure.details["error"] = payload
        relations = mocker.patch.object(commands, "relations", side_effect=failure)

        result = CliRunner().invoke(cli, ["--config", str(config_path), "--protocol", protocol, "relations"])

        relations.assert_called_once_with()
        assert result.exception is failure
        assert result.exit_code != 0
        assert not result.stdout
        assert not result.stderr

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_error_cells_include_guidance_on_stdout(
        self, cli: click.Command, mocker: MockerFixture, protocol: str
    ) -> None:
        failure = ProjectFailure(
            message="Problem with {error.context}.", context="project", ways_to_fix=["Check {error.context}."]
        )
        mocker.patch("llm_tool_cli.config.project.locate_config", return_value=Err([failure]))

        result = CliRunner().invoke(cli, ["--protocol", protocol, "relations"])

        assert result.exit_code == 3
        if protocol == "automation":
            assert not result.stderr
            assert cell_payloads(json_lines(result.stdout)) == [
                {
                    "type": "error",
                    "code": "project_failure",
                    "context": "project",
                    "content": "Problem with project.\nWay to fix: Check project.",
                }
            ]
        else:
            assert not result.stderr
            assert "Problem with project.\nWay to fix: Check project." in result.stdout

    @pytest.mark.parametrize("unwrap_in_helper", [False, True])
    @pytest.mark.parametrize("reverse", [False, True])
    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_multiple_errors_keep_order_and_use_highest_code(
        self, cli: click.Command, mocker: MockerFixture, unwrap_in_helper: bool, reverse: bool, protocol: str
    ) -> None:
        failures: EnvironmentErrors = [
            cli_errors.InvalidArguments(reason="invalid argument"),
            config_errors.Unreadable(path=Path("/config.toml"), reason="denied"),
            discovery_errors.UnknownRelationFilter(relation=RelationId("missing")),
        ]
        if reverse:
            failures.reverse()

        def fail_selection(
            filename: str, *, cwd: PathInput, path: ProjectConfigPath | None
        ) -> Result[ProjectConfigPath]:
            result: Result[ProjectConfigPath] = Err(failures)
            if unwrap_in_helper:
                result.unwrap()
            return result

        mocker.patch("llm_tool_cli.config.project.locate_config", side_effect=fail_selection)

        result = CliRunner().invoke(cli, ["--protocol", protocol, "relations"])

        assert result.exit_code == 3
        if protocol == "automation":
            assert_error_cells(json_lines(result.stdout), failures)
            assert not result.stderr
        else:
            assert not result.stderr
            separator = ": " if protocol == "human" else "="
            codes = [f"code{separator}{error.code}\n" for error in failures]
            assert all(code in result.stdout for code in codes)
            positions = [result.stdout.index(code) for code in codes]
            assert positions == sorted(positions)
            assert "cli_exit_code" not in result.stdout

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    @pytest.mark.parametrize(
        ("error", "exit_code"),
        [
            (config_errors.DiscoveryFailed(path=Path("/config.toml"), reason="denied"), 2),
            (config_errors.PathResolutionFailed(path=Path("/config.toml"), reason="denied"), 2),
            (config_errors.Unreadable(path=Path("/config.toml"), reason="denied"), 2),
            (config_errors.InvalidEncoding(path=Path("/config.toml"), reason="invalid UTF-8"), 2),
            (config_errors.InvalidToml(path=Path("/config.toml"), reason="invalid TOML"), 2),
            (config_errors.ValidationFailed(path=Path("/config.toml"), reason="invalid version"), 2),
            (config_errors.AlreadyExists(path=Path("/config.toml"), reason="exists"), 2),
            (config_errors.Unwritable(path=Path("/config.toml"), reason="denied"), 2),
            (config_errors.NotFound(path=Path("/project"), reason="config.toml was not found"), 2),
            (
                config_errors.TemplateUnreadable(
                    path=Path("/config.toml"), template="base_config.toml", reason="denied"
                ),
                2,
            ),
            (cli_errors.InvalidArguments(reason="invalid argument"), 1),
            (discovery_errors.UnknownRelationFilter(relation=RelationId("missing")), 3),
            (InvalidProjectPath(path="@/../outside.py"), 3),
            (PathResolutionFailed(path="/project", reason="denied"), 3),
            (SharedFailure(message="shared failure", context="shared"), 3),
            (ProjectFailure(message="project failure", context="local"), 3),
        ],
    )
    def test_error_cells_and_exit_categories(
        self,
        cli: click.Command,
        mocker: MockerFixture,
        protocol: str,
        error: shared_errors.EnvironmentError,
        exit_code: int,
    ) -> None:
        mocker.patch("llm_tool_cli.config.project.locate_config", return_value=Err([error]))

        result = CliRunner().invoke(cli, ["--protocol", protocol, "relations"])

        assert result.exit_code == exit_code
        if protocol == "automation":
            assert_error_cells(json_lines(result.stdout), [error])
            assert result.stderr == ""
        else:
            assert result.stderr == ""
            assert error.format_message() in result.stdout
            prefix = "Error: " if protocol == "human" else "--DEPMESH-CELL "
            assert result.stdout.startswith(prefix)
            separator = ": " if protocol == "human" else "="
            assert ("Error: " if protocol == "human" else "kind=error\n") in result.stdout
            assert f"code{separator}{error.code}\n" in result.stdout

    @pytest.mark.parametrize(
        "original",
        [
            RuntimeError("unexpected failure"),
            shared_errors.InternalError("technical failure"),
            UnwrapErrError("successful value"),
        ],
    )
    def test_unexpected_failure_is_not_rendered_as_expected(
        self, cli: click.Command, monkeypatch: pytest.MonkeyPatch, original: Exception
    ) -> None:

        def fail_version(_distribution: str) -> str:
            raise original

        monkeypatch.setattr(metadata, "version", fail_version)

        result = CliRunner().invoke(cli, ["--protocol", "automation", "version"])

        assert result.exception is original
        assert result.stdout == ""
        assert result.stderr == ""


class TestApp:
    @pytest.mark.parametrize("command", ["deps", "rels"])
    def test_rejects_command_aliases(self, cli: click.Command, command: str) -> None:
        result = CliRunner().invoke(cli, [command])

        assert result.exit_code == 2
        assert not result.stdout
        assert "No such command" in result.stderr

    @pytest.mark.parametrize("option", ["-h", "--help"])
    @pytest.mark.parametrize("command", [[], ["skill"], ["dependencies"]])
    def test_shared_help(self, cli: click.Command, option: str, command: list[str]) -> None:
        result = CliRunner().invoke(cli, [*command, option])

        assert result.exit_code == 0
        assert not result.stderr
        if command == ["dependencies"]:
            assert "RELATION_ID" in result.stdout
        elif command == ["skill"]:
            assert "initialization" in result.stdout
            assert "workflows" not in result.stdout
        else:
            assert "--show-completion" in result.stdout
            assert "--install-completion" in result.stdout
            assert "--cache-dir" in result.stdout

    def test_skill_completion_uses_local_documents(self, cli: click.Command) -> None:
        result = CliRunner().invoke(
            cli,
            [],
            prog_name="depmesh",
            env={"_DEPMESH_COMPLETE": "complete_bash", "COMP_WORDS": "depmesh skill i", "COMP_CWORD": "2"},
        )

        assert result.exit_code == 0
        assert result.stdout.splitlines() == ["initialization"]
        assert not result.stderr

    @pytest.mark.parametrize("option", ["-p", "--protocol"])
    @pytest.mark.parametrize("protocol", ["invalid", "{protocol}", "{"])
    def test_protocol_choices__match_cli_contract(self, cli: click.Command, option: str, protocol: str) -> None:
        result = CliRunner().invoke(cli, [option, protocol, "dependencies", "./src/a.py"])

        assert result.exit_code == 1
        assert result.stdout.startswith("--DEPMESH-CELL ")
        assert result.stdout.count(" BEGIN--\n") == 1
        assert "kind=error\n" in result.stdout
        assert "code=invalid_arguments\n" in result.stdout
        assert protocol in result.stdout
        assert "human" in result.stdout
        assert "llm" in result.stdout
        assert "automation" in result.stdout
        assert result.stderr == ""


class TestDependencies:
    @pytest.mark.parametrize(
        "check",
        [
            "",
            f'[checks.coverage]\nrelation = "tested_by"\n{CHECK_STATUSES}\nfiles = "probe"\n',
        ],
        ids=["unused", "check_fileset"],
    )
    def test_discovers_dependencies_without_running_unused_fileset_commands(
        self, cli: click.Command, tmp_path: Path, check: str
    ) -> None:
        write_project(tmp_path)
        config_path = tmp_path / "depmesh.toml"
        marker = tmp_path / "command-ran"
        command = [sys.executable, "-c", f"from pathlib import Path\nPath({str(marker)!r}).touch()"]
        with config_path.open("a", encoding="utf-8") as config:
            config.write(f"\n[filesets.probe]\ncommand = {json.dumps(command)}\n{check}")

        result = CliRunner().invoke(
            cli, ["--config", str(config_path), "-p", "automation", "dependencies", "@/src/a.py"]
        )

        assert result.exit_code == 0, result.stdout
        assert not marker.exists()
        assert cell_payloads(json_lines(result.stdout)) == [
            {
                "type": "dependency",
                "relation": "tests",
                "dependency": "@/tests/test_a.py",
                "state": "present",
                "content": None,
            }
        ]

    @staticmethod
    @pytest.mark.parametrize(
        ("relation", "artifact", "dependency", "state"),
        [
            ("links", "@/source.py", "@/future.py", "missing"),
            ("linked_by", "@/future.py", "@/source.py", "present"),
        ],
    )
    def test_follows_deep_references_without_evaluating_unrelated_filesets(
        cli: click.Command,
        deep_reference_config: Path,
        relation: str,
        artifact: str,
        dependency: str,
        state: str,
    ) -> None:
        # Both paths have conflicting module bindings in this unrelated fileset.
        with deep_reference_config.open("a", encoding="utf-8") as config:
            config.write('unused = { files = "@/{*module} | @/{*module}.py", properties = { module = "{module}" } }\n')

        result = CliRunner().invoke(
            cli, ["--config", str(deep_reference_config), "-p", "automation", "dependencies", "-r", relation, artifact]
        )

        assert result.exit_code == 0, result.exception
        assert cell_payloads(json_lines(result.stdout)) == [
            {"type": "dependency", "relation": relation, "dependency": dependency, "state": state, "content": None}
        ]

    def test_automation_reverse_filter_limits_results(self, cli: click.Command, tmp_path: Path) -> None:
        write_project(tmp_path)
        config_path = tmp_path / "depmesh.toml"

        result = CliRunner().invoke(
            cli,
            [
                "--config",
                str(config_path),
                "-p",
                "automation",
                "dependencies",
                "--relation",
                "tested_by",
                "@/src/a.py",
                "@/tests/test_a.py",
            ],
        )

        assert result.exit_code == 0
        assert not result.stderr
        assert cell_payloads(json_lines(result.stdout)) == [
            {
                "type": "dependency",
                "relation": "tested_by",
                "dependency": "@/src/a.py",
                "state": "present",
                "content": None,
            }
        ]

    def test_property_evaluation_failure_suppresses_dependency_results(
        self, cli: click.Command, tmp_path: Path
    ) -> None:
        touch(tmp_path / "first.py")
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3
[relations.tests]
reverse_id = "tested_by"
rules = [
    "valid => first",
    '''  sources[package=$P]
    => sources[package=$P]  ''',
]

[filesets]
valid = "@/a.py"
first = "@/first.py"

[filesets.sources]
files = "@/src/{**package}/{*module}.py"
properties = { package = "{package}" }
""",
            encoding="utf-8",
        )

        result = CliRunner().invoke(
            cli, ["--config", str(config_path), "-p", "automation", "dependencies", "@/a.py", "@/src/api.py"]
        )

        assert result.exit_code == 2
        assert not result.stderr
        (record,) = cell_payloads(json_lines(result.stdout))
        assert record["type"] == "error"
        assert record["code"] == "required_property_binding"
        assert record["binding"] == "package"
        assert record["template"] == "{package}"
        content = record["content"]
        assert isinstance(content, str)
        assert "rule `  sources[package=$P]\n    => sources[package=$P]  ` (`tests`)" in content
        assert "file `@/src/api.py`" in content

    @pytest.mark.parametrize("spelling", ["identifier", "absolute", "relative"])
    def test_rejects_internal_link_for_all_input_spellings(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
    ) -> None:
        write_project(tmp_path)
        link = tmp_path / "src/link.py"
        link.symlink_to(tmp_path / "src/a.py")
        monkeypatch.chdir(tmp_path)
        value = {"identifier": "@/src/link.py", "relative": "src/link.py", "absolute": str(link)}[spelling]

        result = CliRunner().invoke(cli, ["-p", "automation", "dependencies", value])

        assert result.exit_code == 1
        assert_error_cells(
            json_lines(result.stdout),
            [cli_errors.InvalidArguments(reason=InvalidProjectPath(path=str(link)).format_message())],
        )
        assert not result.stderr

    def test_fileset_discovery_uses_shared_enumeration(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "depmesh.toml").write_text(
            """version = 3
[relations.files]
reverse_id = "projects"
rules = ["input => python"]

[filesets]
input = "@/input"
python = "@/**/*.py*"
""",
            encoding="utf-8",
        )
        touch(tmp_path / ".hidden/a.py")
        touch(tmp_path / "ordinary.py")
        touch(tmp_path / "ordinary.py ")
        (tmp_path / "link.py").symlink_to(tmp_path / "ordinary.py")
        (tmp_path / "cycle").symlink_to(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["-p", "automation", "dependencies", "@/input"])

        assert result.exit_code == 0
        assert [r["dependency"] for r in json_lines(result.stdout)] == [
            "@/.hidden/a.py",
            "@/ordinary.py",
            "@/ordinary.py ",
        ]

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_repeated_queries_preserve_payloads_with_random_ids(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protocol: str
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)
        arguments = ["-p", protocol, "dependencies", "@/src/b.py", "@/src/a.py", "@/src/a.py"]

        first = CliRunner().invoke(cli, arguments)
        second = CliRunner().invoke(cli, arguments)

        assert first.exit_code == second.exit_code == 0
        assert first.stderr == second.stderr == ""
        if protocol == "human":
            assert first.stdout == second.stdout
        else:
            assert first.stdout != second.stdout
        if protocol == "automation":
            assert (
                cell_payloads(json_lines(first.stdout))
                == cell_payloads(json_lines(second.stdout))
                == [
                    {
                        "type": "dependency",
                        "relation": "tests",
                        "dependency": "@/tests/test_a.py",
                        "state": "present",
                        "content": None,
                    },
                    {
                        "type": "dependency",
                        "relation": "tests",
                        "dependency": "@/tests/test_b.py",
                        "state": "present",
                        "content": None,
                    },
                ]
            )
        else:
            assert normalize_cell_ids(first.stdout) == normalize_cell_ids(second.stdout)
            assert first.stdout.count("- @/tests/test_a.py\n") == 1
            assert first.stdout.index("- @/tests/test_a.py") < first.stdout.index("- @/tests/test_b.py")

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_reports_explicit_missing_dependency(self, cli: click.Command, tmp_path: Path, protocol: str) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3
[relations.tested_by]
reverse_id = "tests"
rules = ["prospective => targets"]

[filesets]
prospective = "@/prospective.py"
targets = '@/present.py | @/missing.py | @/directory.py | glob("@/glob_only.py")'
""",
            encoding="utf-8",
        )
        touch(tmp_path / "present.py")
        (tmp_path / "directory.py").mkdir()

        result = CliRunner().invoke(
            cli, ["--config", str(config_path), "-p", protocol, "dependencies", "@/prospective.py"]
        )

        assert result.exit_code == 0
        assert not result.stderr
        if protocol == "automation":
            assert cell_payloads(json_lines(result.stdout)) == [
                {
                    "type": "dependency",
                    "relation": "tested_by",
                    "dependency": "@/missing.py",
                    "state": "missing",
                    "content": None,
                },
                {
                    "type": "dependency",
                    "relation": "tested_by",
                    "dependency": "@/present.py",
                    "state": "present",
                    "content": None,
                },
            ]
        else:
            assert [line for line in result.stdout.splitlines() if line.startswith("- ")] == [
                "- @/missing.py (missing)",
                "- @/present.py",
            ]

    def test_home_relative_input(self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        write_project(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path))

        result = CliRunner().invoke(
            cli,
            ["--config", str(tmp_path / "depmesh.toml"), "-p", "automation", "dependencies", "~/src/a.py"],
        )

        assert result.exit_code == 0
        assert cell_payloads(json_lines(result.stdout)) == [
            {
                "type": "dependency",
                "relation": "tests",
                "dependency": "@/tests/test_a.py",
                "state": "present",
                "content": None,
            }
        ]

    def test_rejects_home_relative_fileset_globs(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3
[relations.tests]
reverse_id = "tested_by"
rules = ["source => target"]

[filesets]
source = 'glob("~/src/*.py")'
target = 'glob("~/tests/*.py")'
""",
            encoding="utf-8",
        )
        touch(tmp_path / "tests/test_a.py")
        monkeypatch.setenv("HOME", str(tmp_path))

        result = CliRunner().invoke(
            cli, ["--config", str(config_path), "-p", "automation", "dependencies", "@/src/a.py"]
        )

        assert result.exit_code == 2
        assert not result.stderr
        (record,) = cell_payloads(json_lines(result.stdout))
        assert record["type"] == "error"
        assert record["code"] == "config_validation_failed"
        assert record["path"] == str(config_path)
        reason = record["reason"]
        assert isinstance(reason, str)
        assert InvalidProjectPath(path="~/src/*.py").format_message() in reason
        assert InvalidProjectPath(path="~/tests/*.py").format_message() in reason

    def test_home_expansion_failure_uses_shared_diagnostic(
        self, cli: click.Command, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        write_project(tmp_path)
        expanduser = Path.expanduser

        def expand(path: Path) -> Path:
            if str(path).startswith("~"):
                raise RuntimeError("unknown home")
            return expanduser(path)

        mocker.patch.object(Path, "expanduser", expand)

        result = CliRunner().invoke(
            cli,
            ["--config", str(tmp_path / "depmesh.toml"), "-p", "automation", "dependencies", "~/src/a.py"],
        )

        assert result.exit_code == 3
        record = cell_payloads(json_lines(result.stdout))[0]
        assert record["code"] == "path_resolution_failed"
        assert record["path"] == "~/src/a.py"
        assert record["reason"] == "unknown home"
        assert "cause" not in record
        assert not result.stderr

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_target_symlink_loop_uses_invalid_path_diagnostic(
        self, cli: click.Command, tmp_path: Path, protocol: str
    ) -> None:
        write_project(tmp_path)
        link = tmp_path / "loop"
        link.symlink_to(link)
        target = link / "a.py"

        result = CliRunner().invoke(
            cli, ["--config", str(tmp_path / "depmesh.toml"), "-p", protocol, "dependencies", str(target)]
        )

        assert result.exit_code == 1
        if protocol == "automation":
            diagnostic = json.loads(result.stdout)
            assert diagnostic["code"] == "invalid_arguments"
            assert str(target) in diagnostic["reason"]
            assert "cause" not in diagnostic
            assert not result.stderr
        else:
            assert not result.stderr
            assert str(target) in result.stdout

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_root_resolution_failure_uses_shared_diagnostic(
        self, cli: click.Command, tmp_path: Path, mocker: MockerFixture, protocol: str
    ) -> None:
        write_project(tmp_path)
        root = tmp_path / "loop"
        root.symlink_to(root)
        failure = resolve_project_root(root)
        mocker.patch("depmesh.runtime.commands.resolve_project_root", return_value=failure)

        result = CliRunner().invoke(
            cli, ["--config", str(tmp_path / "depmesh.toml"), "-p", protocol, "dependencies", "@/src/a.py"]
        )

        assert result.exit_code == 3
        error = failure.unwrap_err()[0]
        if protocol == "automation":
            assert_error_cells(json_lines(result.stdout), [error])
            assert not result.stderr
        else:
            assert not result.stderr
            assert error.format_message() in result.stdout

    @pytest.mark.parametrize("explicit", [False, True])
    @pytest.mark.parametrize("command", ["dependencies", "init"])
    def test_config_symlink_is_rejected(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, explicit: bool, command: str
    ) -> None:
        target_root = tmp_path / "target"
        write_project(target_root)
        config_path = tmp_path / "depmesh.toml"
        config_path.symlink_to(target_root / "depmesh.toml")
        touch(tmp_path / "src/a.py")
        monkeypatch.chdir(tmp_path)
        arguments = ["--config", str(config_path)] if explicit else []
        command_arguments = ["@/src/a.py"] if command == "dependencies" else []

        result = CliRunner().invoke(cli, [*arguments, "-p", "automation", command, *command_arguments])

        assert result.exit_code == 3
        assert_error_cells(json_lines(result.stdout), [InvalidProjectPath(path=str(config_path))])
        assert not result.stderr
        assert not project_config.is_set()
        assert config_path.is_symlink()

    def test_empty_config_outputs_no_dependencies(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text("version = 3\n", encoding="utf-8")
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["dependencies", "./src/a.py"])

        assert result.exit_code == 0
        assert result.output == ""

    def test_human_query_output(self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["dependencies", "./src/a.py"])

        assert result.exit_code == 0
        assert normalize_cell_ids(result.output) == (
            "relation: tests\n\nTests related to the input artifacts.\n\n- @/tests/test_a.py\n\n"
        )

    @pytest.mark.parametrize("artifact", ["@/src/a.py", "@/src/../src/./a.py", "@//src//a.py"])
    def test_human_query_accepts_root_anchored_input(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, artifact: str
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["dependencies", artifact])

        assert result.exit_code == 0
        assert normalize_cell_ids(result.output) == (
            "relation: tests\n\nTests related to the input artifacts.\n\n- @/tests/test_a.py\n\n"
        )

    @pytest.mark.parametrize("artifact", ["@/../outside.py", "@/src/a.py/", "@//"])
    def test_invalid_root_anchored_input_keeps_argument_error(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, artifact: str
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["--protocol", "automation", "dependencies", artifact])

        assert result.exit_code == 1
        assert cell_payloads(json_lines(result.stdout))[0] == {
            "type": "error",
            "code": "invalid_arguments",
            "content": f"invalid project path `{artifact}`",
            "reason": f"invalid project path `{artifact}`",
        }
        assert result.stderr == ""

    def test_human_query_accepts_absolute_input(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["dependencies", str(tmp_path / "src" / "a.py")])

        assert result.exit_code == 0
        assert normalize_cell_ids(result.output) == (
            "relation: tests\n\nTests related to the input artifacts.\n\n- @/tests/test_a.py\n\n"
        )

    def test_human_query_accepts_relative_input_from_working_directory(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path / "src")

        result = CliRunner().invoke(cli, ["dependencies", "a.py"])

        assert result.exit_code == 0
        assert normalize_cell_ids(result.output) == (
            "relation: tests\n\nTests related to the input artifacts.\n\n- @/tests/test_a.py\n\n"
        )

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    @pytest.mark.parametrize("filename", ["outside.py", "{name}.py"])
    def test_query_rejects_input_outside_project(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protocol: str, filename: str
    ) -> None:
        write_project(tmp_path)
        outside = tmp_path.parent / filename
        outside.write_text("", encoding="utf-8")
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["--protocol", protocol, "dependencies", str(outside)])

        assert result.exit_code == 1
        reason = f"invalid project path `{outside}`"
        if protocol == "automation":
            assert cell_payloads(json_lines(result.stdout))[0] == {
                "type": "error",
                "code": "invalid_arguments",
                "content": reason,
                "reason": reason,
            }
            assert result.stderr == ""
        else:
            assert reason in result.stdout
            assert result.stderr == ""

    def test_human_query_output_merges_multiple_input_artifacts(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["dependencies", "./src/a.py", "./src/b.py"])

        assert result.exit_code == 0
        assert normalize_cell_ids(result.output) == (
            "relation: tests\n"
            "\n"
            "Tests related to the input artifacts.\n"
            "\n"
            "- @/tests/test_a.py\n"
            "- @/tests/test_b.py\n"
            "\n"
        )

    def test_llm_query_output_includes_relation_description(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["--protocol", "llm", "dependencies", "./src/a.py"])

        assert result.exit_code == 0
        assert normalize_cell_ids(result.output) == (
            "--DEPMESH-CELL <id> BEGIN--\n"
            "kind=dependencies\n"
            "media_type=text/markdown\n"
            "relation=tests\n"
            "type=dependencies\n"
            "\n"
            "Tests related to the input artifacts.\n"
            "\n"
            "- @/tests/test_a.py\n"
            "--DEPMESH-CELL <id> END--\n"
        )

    def test_automation_query_output_is_json_lines(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["--protocol", "automation", "dependencies", "./src/a.py"])

        assert result.exit_code == 0
        assert cell_payloads(json_lines(result.output)) == [
            {
                "type": "dependency",
                "relation": "tests",
                "dependency": "@/tests/test_a.py",
                "state": "present",
                "content": None,
            }
        ]

    def test_reverse_relation_query_output(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["dependencies", "--relation", "tested_by", "./tests/test_a.py"])

        assert result.exit_code == 0
        assert normalize_cell_ids(result.output) == (
            "relation: tested_by\n\nArtifacts tested by the input artifacts.\n\n- @/src/a.py\n\n"
        )

    def test_default_query_output_includes_reverse_relations_when_configured(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["dependencies", "./tests/test_a.py"])

        assert result.exit_code == 0
        assert normalize_cell_ids(result.output) == (
            "relation: tested_by\n\nArtifacts tested by the input artifacts.\n\n- @/src/a.py\n\n"
        )

    def test_protocol_is_not_a_dependencies_option(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["dependencies", "--protocol", "llm", "./src/a.py"])

        assert result.exit_code != 0
        assert "--protocol" in result.output

    @pytest.mark.parametrize("protocol", [None, "human", "llm", "automation"])
    def test_requires_artifacts(self, cli: click.Command, tmp_path: Path, protocol: str | None) -> None:
        options = [] if protocol is None else ["-p", protocol]
        result = CliRunner().invoke(cli, [*options, "--config", str(tmp_path / "missing.toml"), "dependencies"])

        assert result.exit_code == 2
        assert not result.stdout
        assert "ARTIFACT" in result.stderr

    def test_config_error_exit_code(self, cli: click.Command, tmp_path: Path) -> None:
        result = CliRunner().invoke(cli, ["--config", str(tmp_path / "missing.toml"), "dependencies", "./src/a.py"])

        assert result.exit_code == 2
        assert "missing.toml" in result.stdout
        assert result.stderr == ""

    @pytest.mark.parametrize("relation_filter", ["2_tests", " ", " tested_by "])
    def test_malformed_relation_filter_is_an_argument_error(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relation_filter: str
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(
            cli, ["-p", "automation", "dependencies", "--relation", relation_filter, "./src/a.py"]
        )

        assert result.exit_code == 2
        assert not result.stdout
        assert "--relation" in result.stderr
        assert f"Invalid RelationId {relation_filter!r}" in result.stderr

    def test_unknown_relation_filter_is_a_query_error(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)
        previous = construct_workspace(
            Config.model_validate({"version": 3, "relations": {"Tests": {"reverse_id": "tested_by"}}})
        )

        with workspace.scope(previous):
            result = CliRunner().invoke(cli, ["dependencies", "--relation", "Tests", "./src/a.py"])
            assert workspace.get() is previous

        assert result.exit_code == 3
        assert "unknown relation `Tests`" in result.stdout
        assert not result.stderr

    def test_automation_error_is_stdout_json(self, cli: click.Command, tmp_path: Path) -> None:
        config_path = tmp_path / "missing.toml"
        result = CliRunner().invoke(
            cli,
            ["--config", str(config_path), "--protocol", "automation", "dependencies", "./src/a.py"],
        )

        assert result.exit_code == 2
        record = cell_payloads(json_lines(result.stdout))[0]
        assert record == {
            "type": "error",
            "code": "config_not_found",
            "content": f"{config_path}: {record['reason']}",
            "path": str(config_path),
            "reason": record["reason"],
        }
        assert isinstance(record["reason"], str)
        assert "configuration file" in record["reason"]
        assert result.stderr == ""

    def test_automation_invalid_toml_preserves_parser_reason(self, cli: click.Command, tmp_path: Path) -> None:
        config_path = tmp_path / "invalid.toml"
        config_path.write_text("value =\n", encoding="utf-8")

        result = CliRunner().invoke(
            cli,
            ["--config", str(config_path), "--protocol", "automation", "dependencies", "./src/a.py"],
        )

        assert result.exit_code == 2
        record = cell_payloads(json_lines(result.stdout))[0]
        assert record["type"] == "error"
        assert record["code"] == "config_invalid_toml"
        assert record["path"] == str(config_path)
        assert record["content"] == f"{config_path}: {record['reason']}"
        assert isinstance(record["reason"], str)
        assert "line 1" in record["reason"]
        assert result.stderr == ""

    def test_automation_invalid_encoding_preserves_reason(self, cli: click.Command, tmp_path: Path) -> None:
        config_path = tmp_path / "invalid.toml"
        config_path.write_bytes(b"\xff")

        result = CliRunner().invoke(
            cli,
            ["--config", str(config_path), "--protocol", "automation", "dependencies", "./src/a.py"],
        )

        assert result.exit_code == 2
        record = cell_payloads(json_lines(result.stdout))[0]
        assert record["code"] == "config_invalid_encoding"
        assert record["path"] == str(config_path)
        assert record["reason"]
        assert result.stderr == ""

    @pytest.mark.parametrize(
        ("text", "reason"),
        [
            ('version = 3\n[filesets]\na = "source | )"\n', "line 1, column 10"),
            ('version = 3\nobsolete_pending_retention = "0s"\n', "obsolete_pending_retention"),
            (
                'version = 3\n[relations."tested_by "]\nreverse_id = "tests"\n',
                "Invalid RelationId 'tested_by '",
            ),
            (
                f'version = 3\n[checks.2_audit]\nrelation = "governs"\n{CHECK_STATUSES}\n',
                "Invalid CheckName '2_audit'",
            ),
            (
                'version = 3\n[file_selectors]\nall = ["tool"]\n',
                "file_selectors",
            ),
            (
                'version = 3\n[filesets.changed]\ncommand = ["", "branch"]\n',
                "nonempty executable name or path",
            ),
            (
                f'version = 3\n[checks.audit]\nrelation = "governs"\n{CHECK_STATUSES}\n' 'policy = "invalid"\n',
                "checks.audit.policy",
            ),
            (
                f'version = 3\n[checks.audit]\nrelation = "governs"\n{CHECK_STATUSES}\n'
                'modes.default = { policy = "either" }\n',
                "checks.audit.modes",
            ),
            (
                'version = 3\n[relations.governs]\nreverse_id = "governed_by"\n'
                '[checks.audit]\nrelation = "governs"\nstatuses = { passed = "OK", failed = "Error" }\n',
                "checks.audit.statuses",
            ),
            (
                f'version = 3\n[checks.audit]\nrelation = "governs"\n{CHECK_STATUSES}\n'
                'final_statuses = ["passed", "failed"]\n',
                "checks.audit.final_statuses",
            ),
            (
                'version = 3\n[relations.governs]\nreverse_id = "governed_by"\n'
                f'[checks.audit]\nrelation = "governs"\n{STATUS_TABLE}\n'
                '[checks.audit.processors.review]\nkind = "codex_cli"\ninput = ["pending"]\noutput = ["passed"]\n',
                "checks.audit.processors.review.prompt",
            ),
            (
                'version = 3\n[relations.governs]\nreverse_id = "governed_by"\n'
                f'[checks.audit]\nrelation = "governs"\n{STATUS_TABLE}\n'
                '[checks.audit.processors.finish]\nkind = "constant"\ninput = ["pending"]\n'
                'output = ["passed", "failed"]\n',
                "checks.audit.processors.finish.output",
            ),
            (
                'version = 3\n[filesets.docs]\nfiles = "@/README.md"\nproperties = { 2_kind = "docs" }\n',
                "Invalid PropertyName '2_kind'",
            ),
            (
                'version = 3\n[relations.tests]\nreverse_id = "tested_by"\nrules = ["a => a | )"]\n'
                '[filesets]\na = "@/a.py"\n',
                "relations.tests.rules\n  Value error, rule `a => a | )` > target selection at line 1, column 10",
            ),
        ],
    )
    def test_automation_invalid_schema_preserves_validation_details(
        self, cli: click.Command, tmp_path: Path, text: str, reason: str
    ) -> None:
        config_path = tmp_path / "invalid.toml"
        config_path.write_text(text, encoding="utf-8")

        result = CliRunner().invoke(
            cli,
            ["--config", str(config_path), "--protocol", "automation", "dependencies", "./src/a.py"],
        )

        assert result.exit_code == 2
        record = cell_payloads(json_lines(result.stdout))[0]
        assert record["type"] == "error"
        assert record["code"] == "config_validation_failed"
        assert record["content"] == f"{config_path}: {record['reason']}"
        assert record["path"] == str(config_path)
        assert isinstance(record["reason"], str)
        assert reason in record["reason"]
        assert "skill migrations" not in record["reason"]
        assert "validation" not in record
        assert result.stderr == ""

    @staticmethod
    @pytest.mark.parametrize(
        ("text", "fields", "scope", "remedy"),
        [
            (
                'version = 3\n[relations.tested_by]\nreverse_id = "tests"\n'
                '[relations.tests]\nreverse_id = "targets"\n',
                {"code": "duplicate_relation_id", "relation": "tests"},
                "relation `tests`",
                "Assign a unique id to every canonical and reverse relation direction.",
            ),
            (
                'version = 3\n[relations.tests]\nreverse_id = "tested_by"\n'
                f'[checks.coverage]\nrelation = "tested_by"\n{CHECK_STATUSES}\nprerequisites = ["review"]\n',
                {"code": "unknown_check_prerequisite", "prerequisite": "review"},
                "check `coverage`",
                "Declare the referenced check",
            ),
            (
                'version = 3\n[relations.tests]\nreverse_id = "tested_by"\n'
                f'[checks.coverage]\nrelation = "tested_by"\n{CHECK_STATUSES}\nprerequisites = ["coverage"]\n',
                {"code": "check_self_prerequisite"},
                "check `coverage`",
                "Remove the check's own name",
            ),
            (
                'version = 3\n[relations.tests]\nreverse_id = "tested_by"\n'
                f'[checks.coverage]\nrelation = "tested_by"\n{CHECK_STATUSES}\n'
                'files = "changed"\npolicy = "source"\n',
                {"code": "unknown_check_fileset", "fileset": "changed"},
                "check `coverage`",
                "Set files to a declared fileset name or omit it for unrestricted selection.",
            ),
            (
                'version = 3\n[relations.tests]\nreverse_id = "tested_by"\nrules = ["a => a | @/b.py"]\n'
                '[filesets]\na = "@/a.py"\n',
                {"code": "invalid_selection", "reason": "physical selections are not allowed in rules"},
                "rule `a => a | @/b.py` (`tests`) > target > rule selection",
                "Use a selection form allowed in this context.",
            ),
        ],
    )
    def test_automation_declaration_errors_preserve_context(
        cli: click.Command, tmp_path: Path, text: str, fields: dict[str, str], scope: str, remedy: str
    ) -> None:
        config_path = tmp_path / "invalid.toml"
        config_path.write_text(text, encoding="utf-8")

        result = CliRunner().invoke(
            cli, ["--config", str(config_path), "-p", "automation", "dependencies", "@/src/a.py"]
        )

        assert result.exit_code == 2
        assert not result.stderr
        (record,) = cell_payloads(json_lines(result.stdout))
        content = record["content"]
        assert record == {"type": "error", **fields, "content": content}
        assert isinstance(content, str)
        assert content.count(f"Scope: {scope}") == 1
        assert content.count(remedy) == 1

    @pytest.mark.parametrize(
        ("version_header", "expected_reason", "migration_hint"),
        [
            ("version = 2\n", "Unsupported configuration version 2; supported version: 3.", True),
            ("version = 4\n", "Unsupported configuration version 4; supported version: 3.", True),
            ("", "Configuration version is required.", True),
            ("version = true\n", "version must be an integer", False),
            ("version = 3.0\n", "version must be an integer", False),
        ],
        ids=["older", "newer", "missing", "boolean", "float"],
    )
    def test_automation_version_error_precedes_other_schema_errors(
        self, cli: click.Command, tmp_path: Path, version_header: str, expected_reason: str, migration_hint: bool
    ) -> None:
        config_path = tmp_path / "legacy.toml"
        config_path.write_text(
            version_header + """[[relations]]
id = "tests"

[[rules]]
relation = "tests"
input = { type = "glob", pattern = "@/src/{*module}.py" }
output = { type = "files", pattern = "@/tests/test_{module}.py" }
""",
            encoding="utf-8",
        )

        result = CliRunner().invoke(
            cli, ["--config", str(config_path), "-p", "automation", "dependencies", "@/src/main.py"]
        )

        assert result.exit_code == 2
        assert not result.stderr
        (record,) = cell_payloads(json_lines(result.stdout))
        assert record["type"] == "error"
        assert record["code"] == "config_validation_failed"
        assert record["path"] == str(config_path)
        assert "validation" not in record
        reason = record["reason"]
        assert isinstance(reason, str)
        assert reason.startswith("1 validation error")
        assert expected_reason in reason
        assert "skill migrations" not in reason
        content = record["content"]
        assert isinstance(content, str)
        assert content.startswith(f"{config_path}: {reason}\n")
        if migration_hint:
            assert content.count("depmesh skill migrations") == 1
        else:
            assert "skill migrations" not in content


class TestRelations:
    def test_rejects_repeated_fixed_group_across_fileset_and_rule_endpoints(
        self, cli: click.Command, tmp_path: Path
    ) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3
[relations.references]
reverse_id = "referenced_by"
rules = ["docs => drafts"]

[relations.links]
reverse_id = "linked_by"
rules = ["(guides | docs) - drafts => docs | guides"]

[filesets]
docs = "@/docs/*.md"
guides = "@/guides/*.md"
drafts = "@/drafts/*.md"
search = "docs | guides"
""",
            encoding="utf-8",
        )

        result = CliRunner().invoke(cli, ["--config", str(config_path), "-p", "automation", "relations"])

        assert result.exit_code == 2
        assert not result.stderr
        (record,) = cell_payloads(json_lines(result.stdout))
        label = "rule `(guides | docs) - drafts => docs | guides` (`links`)"
        locations = ["fileset `search`", f"{label} > source > difference[0]", f"{label} > target"]
        content = record["content"]
        assert record == {"type": "error", "code": "repeated_fixed_group", "locations": locations, "content": content}
        assert isinstance(content, str)
        assert "repeated fixed group" in content
        assert all(location in content for location in locations)
        assert content.count("Define the group in one named fileset") == 1
        assert content.count("scoped property selectors") == 1

    def test_rejects_equal_normalized_union_operands(self, cli: click.Command, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3

[filesets]
docs = "@/docs/./index.md | @/guide.md | @/docs/index.md"
""",
            encoding="utf-8",
        )

        result = CliRunner().invoke(cli, ["--config", str(config_path), "-p", "automation", "relations"])

        assert result.exit_code == 2
        assert not result.stderr
        (record,) = cell_payloads(json_lines(result.stdout))
        assert record["type"] == "error"
        assert record["code"] == "config_validation_failed"
        assert record["path"] == str(config_path)
        reason = record["reason"]
        assert isinstance(reason, str)
        assert "filesets.docs" in reason
        assert "duplicate union operands at union[0] and union[2]" in reason

    def test_rejects_renamed_property_copy_in_unused_fileset(self, cli: click.Command, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3

[filesets.source]
files = "@/src/*.py"
properties = { module = "example" }

[filesets.derived]
files = "source[module=$M]"
properties = { module_name = "{M}" }
""",
            encoding="utf-8",
        )

        result = CliRunner().invoke(cli, ["--config", str(config_path), "-p", "automation", "relations"])

        assert result.exit_code == 2
        assert not result.stderr
        (record,) = cell_payloads(json_lines(result.stdout))
        content = record["content"]
        assert record == {
            "type": "error",
            "code": "renamed_property_copy",
            "property_name": "module_name",
            "source_property": "module",
            "content": content,
        }
        assert isinstance(content, str)
        assert "Scope: fileset `derived`" in content
        assert "`module_name`" in content
        assert "`module`" in content
        assert content.count("Declare the direct copy under the selected property name.") == 1

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_rejects_duplicate_selectors_in_unused_filesets(
        self, cli: click.Command, tmp_path: Path, protocol: str
    ) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3
[relations.governs]
reverse_id = "governed_by"

[filesets]
readme = "@/README.md"
docs = "@/guide.md | @/./README.md"
""",
            encoding="utf-8",
        )

        result = CliRunner().invoke(cli, ["--config", str(config_path), "-p", protocol, "relations"])

        assert result.exit_code == 2
        assert not result.stderr
        locations = [
            "fileset `readme` > exact path `@/README.md`",
            "fileset `docs` > union[1] > exact path `@/README.md`",
        ]
        if protocol == "automation":
            (record,) = cell_payloads(json_lines(result.stdout))
            content = record["content"]
            assert record == {
                "type": "error",
                "code": "duplicate_physical_selector",
                "locations": locations,
                "content": content,
            }
            assert isinstance(content, str)
        else:
            content = result.stdout
            assert "duplicate_physical_selector" in content
        assert all(location in content for location in locations)
        assert content.count("Declare the selector in one named fileset") == 1
        assert content.count("Expose capture-derived values as properties") == 1

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_absent_description_omits_content_and_media_type(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protocol: str
    ) -> None:
        (tmp_path / "depmesh.toml").write_text(
            'version = 3\n[relations.imports]\nreverse_id = "imported_by"\n',
            encoding="utf-8",
        )
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["-p", protocol, "relations"])

        assert result.exit_code == 0
        assert not result.stderr
        if protocol == "automation":
            assert cell_payloads(json_lines(result.stdout)) == [
                {"type": "relation", "relation": "imported_by", "content": None},
                {"type": "relation", "relation": "imports", "content": None},
            ]
        elif protocol == "llm":
            assert normalize_cell_ids(result.stdout) == (
                "--DEPMESH-CELL <id> BEGIN--\nkind=relation\nrelation=imported_by\ntype=relation\n"
                "--DEPMESH-CELL <id> END--\n"
                "--DEPMESH-CELL <id> BEGIN--\nkind=relation\nrelation=imports\ntype=relation\n"
                "--DEPMESH-CELL <id> END--\n"
            )
        else:
            assert result.stdout == "relation: imported_by\n\nrelation: imports\n\n"

    def test_discovers_nearest_config(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_project(tmp_path)
        nested_root = tmp_path / "nested"
        cwd = nested_root / "deeper"
        cwd.mkdir(parents=True)
        (nested_root / "depmesh.toml").write_text(
            'version = 3\n[relations.nearest]\nreverse_id = "rev_nearest"\n',
            encoding="utf-8",
        )
        monkeypatch.chdir(cwd)

        result = CliRunner().invoke(cli, ["relations"])

        assert result.exit_code == 0
        assert result.stdout == "relation: nearest\n\nrelation: rev_nearest\n\n"

    @pytest.mark.parametrize("config_path", ["home/depmesh.toml", "~/depmesh.toml"])
    def test_explicit_relative_and_home_paths(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config_path: str
    ) -> None:
        home_dir = tmp_path / "home"
        home_dir.mkdir()
        (home_dir / "depmesh.toml").write_text(
            'version = 3\n[relations.selected]\nreverse_id = "selects"\n',
            encoding="utf-8",
        )
        (tmp_path / "depmesh.toml").write_text("version = 1\n", encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("HOME", str(home_dir))

        result = CliRunner().invoke(cli, ["--config", config_path, "relations"])

        assert result.exit_code == 0
        assert result.stdout == "relation: selected\n\nrelation: selects\n\n"

    def test_missing_discovered_config_uses_shared_error(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["--protocol", "automation", "relations"])

        assert result.exit_code == 2
        record = cell_payloads(json_lines(result.stdout))[0]
        assert record == {
            "type": "error",
            "code": "config_not_found",
            "path": str(tmp_path),
            "reason": record["reason"],
            "content": f"{tmp_path}: {record['reason']}",
        }
        assert isinstance(record["reason"], str)
        assert "depmesh.toml" in record["reason"]
        assert result.stderr == ""

    def test_explicit_missing_config_does_not_use_discovery(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["--protocol", "automation", "--config", "missing.toml", "relations"])

        assert result.exit_code == 2
        record = cell_payloads(json_lines(result.stdout))[0]
        assert record["code"] == "config_not_found"
        assert record["path"] == str(tmp_path / "missing.toml")

    def test_human_output(self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["relations"])

        assert result.exit_code == 0
        assert normalize_cell_ids(result.output) == (
            "relation: tested_by\n"
            "\n"
            "Artifacts tested by the input artifacts.\n"
            "\n"
            "relation: tests\n"
            "\n"
            "Tests related to the input artifacts.\n"
            "\n"
        )

    def test_llm_output(self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["--protocol", "llm", "relations"])

        assert result.exit_code == 0
        assert normalize_cell_ids(result.output) == (
            "--DEPMESH-CELL <id> BEGIN--\n"
            "kind=relation\n"
            "media_type=text/markdown\n"
            "relation=tested_by\n"
            "type=relation\n"
            "\n"
            "Artifacts tested by the input artifacts.\n"
            "--DEPMESH-CELL <id> END--\n"
            "--DEPMESH-CELL <id> BEGIN--\n"
            "kind=relation\n"
            "media_type=text/markdown\n"
            "relation=tests\n"
            "type=relation\n"
            "\n"
            "Tests related to the input artifacts.\n"
            "--DEPMESH-CELL <id> END--\n"
        )

    def test_automation_output_preserves_descriptions(self, cli: click.Command, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            'version = 3\n[relations.tests]\nreverse_id = "tested_by"\n'
            'description = "  Tests related to the input artifacts.  "\nreverse_description = "  "\n',
            encoding="utf-8",
        )

        result = CliRunner().invoke(cli, ["--config", str(config_path), "--protocol", "automation", "relations"])

        assert result.exit_code == 0
        assert cell_payloads(json_lines(result.output)) == [
            {
                "type": "relation",
                "relation": "tested_by",
                "content": "  ",
            },
            {
                "type": "relation",
                "relation": "tests",
                "content": "  Tests related to the input artifacts.  ",
            },
        ]

    def test_config_error_exit_code(self, cli: click.Command, tmp_path: Path) -> None:
        result = CliRunner().invoke(cli, ["--config", str(tmp_path / "missing.toml"), "relations"])

        assert result.exit_code == 2
        assert "missing.toml" in result.stdout
        assert result.stderr == ""


class TestFilesets:
    def test_inspects_a_missing_member_through_deep_references(
        self, cli: click.Command, deep_reference_config: Path
    ) -> None:
        result = CliRunner().invoke(
            cli, ["--config", str(deep_reference_config), "-p", "automation", "filesets", "inspect", "@/future.py"]
        )

        assert result.exit_code == 0, result.exception
        assert cell_payloads(json_lines(result.stdout)) == [
            {
                "type": "fileset_memberships",
                "artifact": "@/future.py",
                "state": "missing",
                "memberships": {f"f{i}": {} for i in range(251)},
                "content": None,
            }
        ]

    def test_group_help_lists_subcommands(self, cli: click.Command, tmp_path: Path) -> None:
        result = CliRunner().invoke(cli, ["--config", str(tmp_path / "missing.toml"), "filesets", "--help"])

        assert result.exit_code == 0
        assert not result.stderr
        assert {"list", "inspect", "members"} <= set(result.stdout.partition("Commands")[2].split())

    @pytest.mark.parametrize(
        ("arguments", "diagnostic"),
        [
            (["members"], "NAME"),
            (["members", "one", "two"], "two"),
            (["members", "@/invalid"], "Invalid FilesetName"),
            (["members", "two words"], "Invalid FilesetName"),
            (["inspect"], "ARTIFACT"),
            (["list", "@/extra.py"], "@/extra.py"),
        ],
    )
    def test_subcommand_argument_constraints(
        self, cli: click.Command, tmp_path: Path, arguments: list[str], diagnostic: str
    ) -> None:
        result = CliRunner().invoke(
            cli, ["--config", str(tmp_path / "missing.toml"), "-p", "automation", "filesets", *arguments]
        )

        assert result.exit_code == 2
        assert not result.stdout
        assert diagnostic in result.stderr

    def test_catalog_lists_definitions_without_evaluating_members(self, cli: click.Command, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3
[filesets]
unused = { command = ["./missing"] }

[filesets.sources]
files = "@/src/{**package}/{*module}.py"
properties = { package = "{package}", module = "{module}" }
""",
            encoding="utf-8",
        )
        touch(tmp_path / "src/api.py")

        result = CliRunner().invoke(cli, ["--config", str(config_path), "-p", "automation", "filesets", "list"])

        assert result.exit_code == 0
        assert not result.stderr
        assert cell_payloads(json_lines(result.stdout)) == [
            {
                "type": "fileset",
                "fileset": "sources",
                "properties": ["module={module}", "package={package}"],
                "content": None,
            },
            {"type": "fileset", "fileset": "unused", "properties": [], "content": None},
        ]

    def test_members_resolve_properties_for_sorted_distinct_paths_and_skip_unused_commands(
        self, cli: click.Command, tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        script = tmp_path / "changes.py"
        script.write_text(
            "from pathlib import Path\nPath('ran').touch(exist_ok=False)\n"
            "print('src/z.py')\nprint('src/a.py')\nprint('@/src/./a.py')\nprint('src/skip.txt')\nprint('src/dir.py')"
        )
        touch(tmp_path / "src/z.py")
        (tmp_path / "src/dir.py").mkdir()
        path.write_text(f"""version = 3
[filesets]
unused = {{ command = ["./unused"] }}
changes = {{ command = {json.dumps([sys.executable, script.name])} }}
[filesets.python]
files = "changes & @/src/{{*module}}.py"
properties = {{ name = "{{module}}" }}
""")

        result = CliRunner().invoke(cli, ["--config", str(path), "-p", "automation", "filesets", "members", "python"])

        assert result.exit_code == 0, (result.exception, result.stdout)
        assert not result.stderr
        records = json_lines(result.stdout)
        assert all(record["id"] for record in records)
        assert cell_payloads(records) == [
            {
                "type": "fileset_member",
                "fileset": "python",
                "artifact": f"@/src/{module}.py",
                "state": state,
                "properties": {"name": module},
                "content": None,
            }
            for module, state in [("a", "missing"), ("z", "present")]
        ]

    @pytest.mark.parametrize("protocol", ["human", "llm"])
    def test_members_show_the_fileset_and_missing_paths(
        self, cli: click.Command, tmp_path: Path, protocol: str
    ) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text('version = 3\n[filesets]\n"v-2.docs" = "@/README.md"\n')

        result = CliRunner().invoke(cli, ["--config", str(path), "-p", protocol, "filesets", "members", "v-2.docs"])

        assert result.exit_code == 0, result.stderr
        assert "v-2.docs" in result.stdout
        assert "@/README.md (missing)" in result.stdout
        if protocol == "llm":
            assert "type=fileset_members" in result.stdout.splitlines()

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_members_emit_nothing_for_empty_filesets(self, cli: click.Command, tmp_path: Path, protocol: str) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text('version = 3\n[filesets]\nempty = "[]"\n')

        result = CliRunner().invoke(cli, ["--config", str(path), "-p", protocol, "filesets", "members", "empty"])

        assert result.exit_code == 0, result.stderr
        assert not result.stdout
        assert not result.stderr

    def test_members_reject_an_undeclared_name_without_running_other_commands(
        self, cli: click.Command, tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text('version = 3\n[filesets.changes]\ncommand = ["./missing"]\n')

        result = CliRunner().invoke(cli, ["--config", str(path), "-p", "automation", "filesets", "members", "Changes"])

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        expected = UnknownFilesetArgument(fileset=FilesetName("Changes"))
        assert (error["type"], error["code"], error["fileset"]) == ("error", expected.code, "Changes")
        assert expected.format_message() in str(error["content"])
        assert "depmesh filesets list" in str(error["content"])

    def test_inspection_reuses_one_command_for_all_matching_and_unmatched_paths(
        self, cli: click.Command, tmp_path: Path
    ) -> None:
        script = "from pathlib import Path\nPath('ran').touch(exist_ok=False)\nprint('first')\nprint('second')"
        path = tmp_path / "depmesh.toml"
        path.write_text(f"""version = 3
[filesets.changes]
command = {json.dumps([sys.executable, "-c", script])}
properties = {{ kind = "changed" }}
""")
        args = ["filesets", "inspect", "@/first", "@/other", "@/second"]

        result = CliRunner().invoke(cli, ["--config", str(path), "-p", "automation", *args])

        assert result.exit_code == 0, result.stdout
        assert [(row["artifact"], row["memberships"]) for row in json_lines(result.stdout)] == [
            ("@/first", {"changes": {"kind": "changed"}}),
            ("@/second", {"changes": {"kind": "changed"}}),
        ]

    def test_git_sources_use_only_the_configured_subtree_and_preserve_literal_paths(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for variable in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY"):
            monkeypatch.delenv(variable, raising=False)

        def git(*args: str) -> str:
            return subprocess.run(  # noqa: S603, S607
                ["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True
            ).stdout.strip()

        git("init")
        project = tmp_path / "project"
        path = project / "depmesh.toml"
        touch(path)
        (project / ".gitignore").write_text("ignored.py\n")
        for filename in ["deleted.py", "old.py", "unstaged.py"]:
            (project / filename).write_text(filename)
        (tmp_path / "outside.py").touch()
        git("add", ".")
        tree = git("write-tree")
        (project / "old.py").rename(project / "renamed.py")
        (project / "deleted.py").unlink()
        (tmp_path / "outside.py").unlink()
        git("add", "-A")
        (project / "unstaged.py").write_text("changed")
        (project / "ignored.py").touch()
        touch(project / "@/literal.py")
        (project / " café\nspace.py").touch()
        (tmp_path / "outside-new.py").touch()
        path.write_text(f"""version = 3
[filesets]
staged = {{ git = "diff", revision = "{tree}", staged = true }}
tracked = {{ git = "diff", revision = "{tree}" }}
untracked = {{ git = "untracked" }}
python = "(tracked | untracked) & @/**/*.py"
""")

        def members(fileset: str) -> list[tuple[object, object]]:
            args = ["--config", str(path), "-p", "automation", "filesets", "members", fileset]
            result = CliRunner().invoke(cli, args)
            assert result.exit_code == 0, (result.exception, result.stdout)
            return [(row["artifact"], row["state"]) for row in json_lines(result.stdout)]

        staged = [("@/deleted.py", "missing"), ("@/old.py", "missing"), ("@/renamed.py", "present")]
        untracked = [("@/ café\nspace.py", "present"), ("@/@/literal.py", "present")]
        assert members("staged") == staged
        assert members("tracked") == sorted([*staged, ("@/unstaged.py", "present"), ("@/depmesh.toml", "present")])
        assert members("untracked") == untracked
        assert members("python") == sorted([*staged, *untracked, ("@/unstaged.py", "present")])

    def test_unknown_git_revision_is_an_environment_error_only_when_selected(
        self, cli: click.Command, tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text('version = 3\n[filesets.changes]\ngit = "diff"\nrevision = "unknown"\n')
        args = ["--config", str(path), "-p", "automation", "filesets"]

        listed = CliRunner().invoke(cli, [*args, "list"])
        selected = CliRunner().invoke(cli, [*args, "members", "changes"])

        assert listed.exit_code == 0, listed.stdout
        assert selected.exit_code == 3
        (error,) = cell_payloads(json_lines(selected.stdout))
        assert error["code"] == "fileset_command_failed"
        assert error["returncode"]
        assert error["stderr"]
        assert "fileset `changes`" in str(error["content"])

    def test_memberships_use_configuration_root_and_invocation_directory(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config_path = tmp_path / "custom.toml"
        config_path.write_text(
            """version = 3
[filesets]
python = "commands[package=missing]"

[filesets.modules]
files = "commands[module=$module, package=missing]"
properties = { module = "example.{module}", kind = "" }

[filesets.commands]
files = '''
    @/commands/{*package}/{*command}.py
    | @/src/{*command}.py
'''
properties = { module = "{command}", package = "{package?}", kind = "command=tool " }
""",
            encoding="utf-8",
        )
        touch(tmp_path / "src/tool.py")
        monkeypatch.chdir(tmp_path / "src")

        result = CliRunner().invoke(
            cli, ["--config", "../custom.toml", "-p", "automation", "filesets", "inspect", "tool.py"]
        )

        assert result.exit_code == 0
        assert not result.stderr
        assert cell_payloads(json_lines(result.stdout)) == [
            {
                "type": "fileset_memberships",
                "artifact": "@/src/tool.py",
                "state": "present",
                "memberships": {
                    "commands": {"kind": "command=tool ", "module": "tool"},
                    "modules": {"module": "example.tool"},
                    "python": {},
                },
                "content": None,
            },
        ]

    @pytest.mark.parametrize(("protocol", "separator"), [("human", ": "), ("llm", "=")])
    def test_marks_missing_input_with_its_memberships(
        self, cli: click.Command, tmp_path: Path, protocol: str, separator: str
    ) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text('version = 3\n[filesets]\npython = "@/src/*.py"\n', encoding="utf-8")

        result = CliRunner().invoke(
            cli, ["--config", str(config_path), "-p", protocol, "filesets", "inspect", "@/src/future.py"]
        )

        assert result.exit_code == 0
        assert not result.stderr
        lines = result.stdout.splitlines()
        assert f"artifact{separator}@/src/future.py" in lines
        assert f"state{separator}missing" in lines
        assert "- python []" in lines

    @pytest.mark.parametrize(("protocol", "separator"), [("human", ": "), ("llm", "="), ("automation", "")])
    def test_inspects_path_with_trailing_space(
        self, cli: click.Command, tmp_path: Path, protocol: str, separator: str
    ) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text('version = 3\n[filesets]\nentries = "@/dir/*"\n', encoding="utf-8")
        filename = " "
        touch(tmp_path / "dir" / filename)
        artifact = f"@/dir/{filename}"

        result = CliRunner().invoke(
            cli, ["--config", str(config_path), "-p", protocol, "filesets", "inspect", artifact]
        )

        assert result.exit_code == 0, result.exception
        assert not result.stderr
        if protocol == "automation":
            assert cell_payloads(json_lines(result.stdout)) == [
                {
                    "type": "fileset_memberships",
                    "artifact": artifact,
                    "state": "present",
                    "memberships": {"entries": {}},
                    "content": None,
                }
            ]
        else:
            assert f"artifact{separator}{json.dumps(artifact)}" in result.stdout.splitlines()

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_inspection_omits_artifacts_without_memberships(
        self, cli: click.Command, tmp_path: Path, protocol: str
    ) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text('version = 3\n[filesets]\nreadme = "@/README.md"\n', encoding="utf-8")
        touch(tmp_path / "unmatched.txt")

        result = CliRunner().invoke(
            cli, ["--config", str(config_path), "-p", protocol, "filesets", "inspect", "@/unmatched.txt"]
        )

        assert result.exit_code == 0
        assert result.stdout == ""
        assert result.stderr == ""

    @pytest.mark.parametrize("kind", ["directory", "fifo"])
    def test_inspection_omits_ineligible_paths_matching_a_fileset(
        self, cli: click.Command, tmp_path: Path, kind: str
    ) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text('version = 3\n[filesets]\nentries = "@/entry"\n', encoding="utf-8")
        entry = tmp_path / "entry"
        if kind == "directory":
            entry.mkdir()
        elif hasattr(os, "mkfifo"):
            os.mkfifo(entry)
        else:
            pytest.skip("FIFO creation is unavailable.")

        result = CliRunner().invoke(
            cli, ["--config", str(config_path), "-p", "automation", "filesets", "inspect", "@/entry"]
        )

        assert result.exit_code == 0
        assert not result.stdout
        assert not result.stderr

    @pytest.mark.parametrize("arguments", [["list"], ["members", "undeclared"], ["inspect", "@/../outside"]])
    def test_validates_selected_config_first(self, cli: click.Command, tmp_path: Path, arguments: list[str]) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text("version = 1\n", encoding="utf-8")

        result = CliRunner().invoke(cli, ["--config", str(config_path), "-p", "automation", "filesets", *arguments])

        assert result.exit_code == 2
        assert not result.stderr
        (record,) = cell_payloads(json_lines(result.stdout))
        assert record["type"] == "error"
        assert record["code"] == "config_validation_failed"

    def test_property_failure_suppresses_earlier_memberships(self, cli: click.Command, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3
[filesets]
first = "@/a.py"

[filesets.packages]
files = "@/src/{**package}/{*module}.py"
properties = { package = "{package}" }
""",
            encoding="utf-8",
        )

        result = CliRunner().invoke(
            cli, ["--config", str(config_path), "-p", "automation", "filesets", "inspect", "@/a.py", "@/src/api.py"]
        )

        assert result.exit_code == 2
        assert not result.stderr
        (record,) = cell_payloads(json_lines(result.stdout))
        assert record["type"] == "error"
        assert record["code"] == "required_property_binding"
        assert record["binding"] == "package"
        assert record["template"] == "{package}"
        content = record["content"]
        assert isinstance(content, str)
        assert "Scope: fileset query > fileset `packages` > file `@/src/api.py` > property `package`" in content


class TestScanChecks:
    def test_undeclared_output_prevents_fileset_and_cache_access(self, cli: click.Command, tmp_path: Path) -> None:
        write_project(tmp_path)
        path = tmp_path / "depmesh.toml"
        marker = tmp_path / "command-ran"
        command = [sys.executable, "-c", f"from pathlib import Path\nPath({str(marker)!r}).touch()"]
        with path.open("a", encoding="utf-8") as config:
            config.write(f"""
[filesets.probe]
command = {json.dumps(command)}
[checks.audit]
relation = "tests"
{STATUS_TABLE}
files = "probe"
policy = "source"
[checks.audit.processors.retry]
kind = "command"
command = ["./unused"]
input = ["pending"]
output = ["passed", "unknown"]
""")
        cache = tmp_path / "cache"
        options = ["--config", str(path), "--cache-dir", str(cache), "-p", "automation"]

        result = CliRunner().invoke(cli, [*options, "checks", "scan", "--context", "test"])

        assert result.exit_code == 2
        (error,) = cell_payloads(json_lines(result.stdout))
        assert error["code"] == "config_validation_failed"
        reason = error["reason"]
        assert isinstance(reason, str)
        assert all(fragment in reason for fragment in ("checks.audit", "retry", "unknown"))
        assert not marker.exists()
        assert not cache.exists()

    def test_exact_context_separates_results_for_identical_inputs(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        check_payloads(cli, scanned, "mark", "failed", "--all", "--report", "details")
        original = check_payloads(cli, scanned, "query")
        context = " Review:ci/α "

        (scan,) = check_payloads(cli, scanned, "scan", context=context)

        assert scan["records_created"] == 4
        assert scan["statuses"] == {"pending": 4}
        rows = check_payloads(cli, scanned, "query", context=context)
        assert len(rows) == 4
        assert all(row["status"] == "pending" and row["report"] is None for row in rows)
        assert {row["record_id"] for row in original}.isdisjoint(row["record_id"] for row in rows)
        for other in (context.strip(), context.lower(), " "):
            assert check_payloads(cli, scanned, "query", context=other) == []
        assert check_payloads(cli, scanned, "query") == original

    def test_scan_invalidates_and_expires_records_only_in_its_context(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, mocker: MockerFixture
    ) -> None:
        check_payloads(cli, scanned, "scan", context="other")
        untouched = check_payloads(cli, scanned, "query", context="other")
        (tmp_path / "src/b.py").write_text("changed")

        check_payloads(cli, scanned, "scan")

        outdated = check_payloads(cli, scanned, "query", "--outdated")
        assert len(outdated) == 2
        assert check_payloads(cli, scanned, "query", context="other") == untouched
        advance_two_days(mocker)
        check_payloads(cli, scanned, "scan", context="other")
        assert check_payloads(cli, scanned, "query", "--outdated") == outdated
        (scan,) = check_payloads(cli, scanned, "scan")
        assert scan["records_removed"] == 2
        assert check_payloads(cli, scanned, "query", "--outdated") == []

    def test_group_help_lists_scan(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["checks", "--help"])

        assert result.exit_code == 0
        assert "scan" in result.stdout.partition("Commands")[2].split()

    @pytest.mark.parametrize("option", ["--check", "--relation"])
    def test_rejects_malformed_identifiers(self, cli: click.Command, option: str) -> None:
        result = CliRunner().invoke(cli, ["-p", "automation", "checks", "scan", "--context", "test", option, "2_bad"])

        assert result.exit_code == 2
        assert not result.stdout
        assert option in result.stderr
        assert "2_bad" in result.stderr

    @pytest.mark.parametrize(
        "arguments",
        [
            ["--all"],
            ["--frontier"],
            ["--if-current"],
            ["--fields", "check"],
            ["--order-by", "target"],
            ["--outdated"],
            ["--older-than", "1d"],
            ["--fileset", "changes"],
            ["--files-from", "-"],
            ["--directory", "@/src"],
            ["--match", "both"],
            ["--policy", "both"],
            ["@/src/a.py"],
        ],
    )
    def test_rejects_unsupported_options_and_positional_arguments(
        self, cli: click.Command, arguments: list[str]
    ) -> None:
        result = CliRunner().invoke(cli, ["checks", "scan", "--context", "test", *arguments])

        assert result.exit_code == 2
        assert not result.stdout
        assert arguments[0] in result.stderr

    @pytest.mark.parametrize("protocol", ["human", "llm"])
    def test_default_scan_queues_shared_pairs_per_check(
        self, cli: click.Command, tmp_path: Path, protocol: str
    ) -> None:
        write_project(tmp_path)
        path = tmp_path / "depmesh.toml"
        with path.open("a", encoding="utf-8") as config:
            config.write(f'\n[checks.review]\nrelation = "tested_by"\n{CHECK_STATUSES}\n')
            config.write(f'[checks.audit]\nrelation = "tests"\n{CHECK_STATUSES}\n')
        cache = tmp_path / "cache"

        result = CliRunner().invoke(
            cli,
            ["--config", str(path), "--cache-dir", str(cache), "-p", protocol, "checks", "scan", "--context", "test"],
        )

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        assert cache.is_dir()
        lines = [line.split() for line in result.stdout.splitlines()]
        assert ["review", "2", "pending=2"] in lines
        assert ["audit", "2", "pending=2"] in lines
        assert ["Total", "4", "pending=4"] in lines
        assert ["Files", "examined", "4"] in lines
        assert ["Records", "created", "4"] in lines
        assert ["Records", "removed", "0"] in lines
        if protocol == "llm":
            assert "type=check_scan" in result.stdout.splitlines()

    def test_scans_all_pairs_and_uses_configured_filesets_only_for_selected_checks(
        self, cli: click.Command, tmp_path: Path
    ) -> None:
        write_project(tmp_path)
        path = tmp_path / "depmesh.toml"
        (tmp_path / "src/a.py").unlink()
        script = tmp_path / "changed.py"
        script.write_text("from pathlib import Path\nPath('ran').touch(exist_ok=False)\nprint('src/a.py')")
        with path.open("a", encoding="utf-8") as config:
            config.write(f"""
[filesets.changes]
command = {json.dumps([sys.executable, script.name])}
[filesets.unused]
command = ["./unused"]
[relations.links]
reverse_id = "linked_by"
rules = ["sources => tests"]
[relations.other]
reverse_id = "other_reverse"
[checks.reverse]
relation = "tested_by"
{CHECK_STATUSES}
files = "changes"
policy = "target"
[checks.coverage]
relation = "tests"
{CHECK_STATUSES}
files = "changes"
policy = "source"
[checks.links]
relation = "links"
{CHECK_STATUSES}
files = "changes"
[checks.excluded]
relation = "other"
{CHECK_STATUSES}
files = "unused"
[checks.unnamed]
relation = "tests"
{CHECK_STATUSES}
files = "unused"
""")
        options = ["--config", str(path), "--cache-dir", str(tmp_path / "cache"), "-p", "automation"]
        checks = ["--check", "links", "--check", "coverage", "--check", "reverse", "--check", "excluded"]

        result = CliRunner().invoke(
            cli,
            [
                *options,
                "checks",
                "scan",
                "--context",
                "test",
                *checks,
                "--relation",
                "tested_by",
                "-r",
                "links",
            ],
        )

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        assert (tmp_path / "ran").exists()
        assert cell_payloads(json_lines(result.stdout)) == [
            {
                "type": "check_scan",
                "checks": [
                    {"check": "reverse", "pairs": 2, "statuses": {"pending": 2}},
                    {"check": "coverage", "pairs": 2, "statuses": {"pending": 2}},
                    {"check": "links", "pairs": 4, "statuses": {"pending": 4}},
                ],
                "pairs": 8,
                "statuses": {"pending": 8},
                "files_examined": 4,
                "records_created": 8,
                "records_removed": 0,
                "content": None,
            }
        ]

    def test_shares_a_command_across_a_composed_fileset_and_relation_for_a_deleted_source(
        self, cli: click.Command, tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        script = "from pathlib import Path\nPath('ran').touch(exist_ok=False)\nprint('src/gone.py')"
        path.write_text(f"""version = 3
[filesets]
changes = {{ command = {json.dumps([sys.executable, "-c", script])} }}
python = "@/src/*.py"
changed_python = "python & changes"
readme = "@/README.md"

[relations.docs]
reverse_id = "documents"
rules = ["changed_python => readme"]

[checks.review]
relation = "docs"
{CHECK_STATUSES}
files = "changed_python"
policy = "source"
""")
        touch(tmp_path / "README.md")
        options = ["--config", str(path), "--cache-dir", str(tmp_path / "cache")]

        (scan,) = check_payloads(cli, options, "scan")

        assert scan["records_created"] == 1
        (row,) = check_payloads(cli, options, "query")
        assert (row["source"], row["source_state"], row["target"]) == ("@/src/gone.py", "missing", "@/README.md")

    def test_overlapping_scans_reuse_only_the_selected_cache(self, cli: click.Command, tmp_path: Path) -> None:
        project = tmp_path / "project"
        write_project(project)
        path = project / "depmesh.toml"
        with path.open("a", encoding="utf-8") as config:
            config.write(f"""
[filesets.changes]
command = {json.dumps([sys.executable, "-c", "print('src/b.py')"])}
[checks.audit]
relation = "tested_by"
{CHECK_STATUSES}
files = "changes"
policy = "source"
""")
        alias = tmp_path / "alias"
        alias.symlink_to(project, target_is_directory=True)
        alternate = alias / "custom.toml"
        alternate.write_bytes(path.read_bytes())
        for root, selected, created in [
            ("first", path, 2),
            ("first", alternate, 0),
            ("second", path, 2),
            ("first", path, 0),
        ]:
            options = ["--config", str(selected), "--cache-dir", str(tmp_path / root), "-p", "automation"]
            result = CliRunner().invoke(cli, [*options, "checks", "scan", "--context", "test"])

            assert result.exit_code == 0, result.stdout
            (summary,) = cell_payloads(json_lines(result.stdout))
            assert summary["checks"] == [{"check": "audit", "pairs": 2, "statuses": {"pending": 2}}]
            assert summary["files_examined"] == 4
            assert summary["records_created"] == created
            assert summary["records_removed"] == 0

    def test_scan_invalidates_other_checks_but_replaces_pairs_only_for_the_selected_check(
        self, cli: click.Command, tmp_path: Path
    ) -> None:
        write_project(tmp_path)
        path = tmp_path / "depmesh.toml"
        with path.open("a", encoding="utf-8") as config:
            config.write(f"""
[filesets.changes]
command = {json.dumps([sys.executable, "-c", "print('src/a.py')"])}
[checks.review]
relation = "tests"
{CHECK_STATUSES}
files = "changes"
policy = "target"
[checks.audit]
relation = "tested_by"
{CHECK_STATUSES}
""")
        options = ["--config", str(path), "--cache-dir", str(tmp_path / "cache"), "-p", "automation"]
        args = [*options, "checks", "scan", "--context", "test"]
        initial = CliRunner().invoke(cli, args)
        assert initial.exit_code == 0, initial.stdout
        assert json.loads(initial.stdout)["records_created"] == 4
        (tmp_path / "src/a.py").write_text("changed")

        result = CliRunner().invoke(cli, [*args, "--check", "review"])

        assert result.exit_code == 0, result.stdout
        (summary,) = cell_payloads(json_lines(result.stdout))
        assert summary["checks"] == [{"check": "review", "pairs": 2, "statuses": {"pending": 2}}]
        assert summary["files_examined"] == 4
        assert summary["records_created"] == 1
        assert summary["records_removed"] == 0
        pending = check_payloads(cli, options, "query", "--outdated", "--status", "pending")
        assert [(row["check"], row["source"]) for row in pending] == [
            ("review", "@/src/a.py"),
            ("audit", "@/src/a.py"),
        ]
        restored = CliRunner().invoke(cli, args)
        assert restored.exit_code == 0, restored.stdout
        assert json.loads(restored.stdout)["records_created"] == 1

    def test_cache_error_suppresses_summary_and_preserves_unrelated_data(
        self, cli: click.Command, tmp_path: Path
    ) -> None:
        write_project(tmp_path)
        path = tmp_path / "depmesh.toml"
        with path.open("a", encoding="utf-8") as config:
            config.write(f'\n[checks.audit]\nrelation = "tests"\n{CHECK_STATUSES}\n')
        cache = tmp_path / "cache"
        cache.write_text("unrelated")
        options = ["--config", str(path), "--cache-dir", str(cache), "-p", "automation"]

        result = CliRunner().invoke(cli, [*options, "checks", "scan", "--context", "test"])

        assert result.exit_code == 3
        (error,) = cell_payloads(json_lines(result.stdout))
        assert error["type"] == "error"
        assert error["code"] == "cache_access_failed"
        assert error["path"] == str(cache)
        assert cache.read_text() == "unrelated"

    def test_empty_default_scan_reports_zero_totals(self, cli: click.Command, tmp_path: Path) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text("version = 3\n")
        cache = tmp_path / "cache"

        options = ["--config", str(path), "--cache-dir", str(cache), "-p", "automation"]
        result = CliRunner().invoke(cli, [*options, "checks", "scan", "--context", "test"])

        assert result.exit_code == 0, result.stdout
        assert not cache.exists()
        assert cell_payloads(json_lines(result.stdout)) == [
            {
                "type": "check_scan",
                "checks": [],
                "pairs": 0,
                "statuses": {},
                "files_examined": 0,
                "records_created": 0,
                "records_removed": 0,
                "content": None,
            }
        ]

    def test_reports_check_errors_before_relation_errors(self, cli: click.Command, tmp_path: Path) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text(
            'version = 3\n[relations.tests]\nreverse_id = "tested_by"\n'
            f'[checks.audit]\nrelation = "tests"\n{CHECK_STATUSES}\n'
        )
        filters = ["--check", "unknown", "--check", "audit", "--relation", "missing"]
        cache = tmp_path / "cache"
        options = ["--config", str(path), "--cache-dir", str(cache), "-p", "automation"]

        result = CliRunner().invoke(cli, [*options, "checks", "scan", "--context", "test", *filters])

        assert result.exit_code == 1
        assert not cache.exists()
        assert not result.stderr
        errors: EnvironmentErrors = [
            UnknownCheck(check=CheckName("unknown")),
            UnknownRelationFilter(relation=RelationId("missing")),
        ]
        records = cell_payloads(json_lines(result.stdout))
        for record, error in zip(records, errors, strict=True):
            assert record["type"] == "error"
            assert record["code"] == error.code
            assert error.format_message() in str(record["content"])

    def test_fileset_failure_suppresses_summary(self, cli: click.Command, tmp_path: Path) -> None:
        path = tmp_path / "depmesh.toml"
        command = [sys.executable, "-c", "raise SystemExit(7)"]
        path.write_text(
            f"version = 3\n[filesets.changes]\ncommand = {json.dumps(command)}\n"
            f'[relations.tests]\nreverse_id = "tested_by"\n[checks.audit]\nrelation = "tests"\n{CHECK_STATUSES}\n'
            'files = "changes"\n'
        )

        cache = tmp_path / "cache"
        options = ["--config", str(path), "--cache-dir", str(cache), "-p", "automation"]
        result = CliRunner().invoke(cli, [*options, "checks", "scan", "--context", "test"])

        assert result.exit_code == 3
        assert not cache.exists()
        assert not result.stderr
        (record,) = cell_payloads(json_lines(result.stdout))
        assert record["type"] == "error"
        assert record["code"] == FilesetCommandFailed(returncode=7, stderr="").code
        assert record["returncode"] == 7
        assert "Scope: fileset `changes`" in str(record["content"])


@pytest.fixture
def scanned(cli: click.Command, tmp_path: Path) -> list[str]:
    write_project(tmp_path)
    path = tmp_path / "depmesh.toml"
    with path.open("a", encoding="utf-8") as config:
        config.write(f"""
[filesets.changes]
command = {json.dumps([sys.executable, "-c", "print('src/b.py')"])}
[relations.links]
reverse_id = "linked_by"
[checks.audit]
relation = "tested_by"
description = "Check coverage."
{CHECK_STATUSES}
policy = "source"
[checks.review]
relation = "tests"
{CHECK_STATUSES}
""")
    options = ["--config", str(path), "--cache-dir", str(tmp_path / "cache")]
    result = CliRunner().invoke(cli, [*options, "checks", "scan", "--context", "test"])
    assert result.exit_code == 0, result.stdout
    return options


def check_payloads(
    cli: click.Command, options: list[str], *arguments: str, stdin: bytes | None = None, context: str = "test"
) -> list[dict[str, object]]:
    args = [*options, "-p", "automation", "checks", *arguments, "--context", context]
    result = CliRunner().invoke(cli, args, input=stdin)
    assert result.exit_code == 0, (result.exception, result.stdout, result.stderr)
    assert not result.stderr
    return cell_payloads(json_lines(result.stdout))


@pytest.fixture
def dependent_checks(tmp_path: Path, scanned: list[str]) -> list[str]:
    path = tmp_path / "depmesh.toml"
    path.write_text(path.read_text().replace("[checks.audit]", '[checks.audit]\nprerequisites = ["review"]'))
    return scanned


def advance_two_days(mocker: MockerFixture) -> None:
    mocker.patch.object(time, "time_ns", return_value=time.time_ns() + 2 * 86_400 * 1_000_000_000)


@pytest.fixture
def aged_results(cli: click.Command, scanned: list[str], mocker: MockerFixture) -> list[str]:
    """Both checks failed for a.py two days ago. Both b.py records are still pending."""
    check_payloads(cli, scanned, "mark", "failed", "--source", "@/src/a.py", "--report", "initial")
    advance_two_days(mocker)
    return scanned


class TestReadFileList:
    @pytest.mark.parametrize(
        ("data", "paths"),
        [(b"", set()), ("café\r\n@/café\nsrc/./a.py".encode(), {"@/café", "@/src/a.py"})],
    )
    def test_reads_path_bytes_without_text_decoding_by_the_stream(
        self, mocker: MockerFixture, data: bytes, paths: set[str]
    ) -> None:
        with TextIOWrapper(BytesIO(data), encoding="ascii") as stream:
            mocker.patch.object(sys, "stdin", stream)
            assert _read_file_list().unwrap() == paths

    def test_unavailable_stdin_reports_a_file_list_read_failure(self, mocker: MockerFixture) -> None:
        mocker.patch.object(sys, "stdin", None)

        assert _read_file_list().is_err(FileListReadFailed)

    def test_closed_stdin_reports_a_file_list_read_failure(self, mocker: MockerFixture) -> None:
        with TextIOWrapper(BytesIO()) as stream:
            stream.close()
            mocker.patch.object(sys, "stdin", stream)
            assert _read_file_list().is_err(FileListReadFailed)

    def test_read_failure_preserves_the_cause(self, mocker: MockerFixture) -> None:
        stream = mocker.patch.object(sys, "stdin")
        stream.buffer.read.side_effect = PermissionError("access denied")

        (error,) = _read_file_list().unwrap_err()

        assert isinstance(error, FileListReadFailed)
        assert "access denied" in error.reason
        assert isinstance(error.cause, PermissionError)


class TestRecordSelection:
    def test_record_commands_ignore_configured_processing_files_without_a_direct_filter(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        config = path.read_text().replace("[checks.audit]", '[checks.audit]\nfiles = "changes"')
        path.write_text(config.replace("print('src/b.py')", "raise SystemExit(7)"))

        (marked,) = check_payloads(cli, scanned, "mark", "passed", "--all")

        assert marked["records_changed"] == 4
        assert len(check_payloads(cli, scanned, "query", "--status", "passed")) == 4
        (summary,) = check_payloads(cli, scanned, "summary")
        assert summary["statuses"] == {"passed": 4}
        (deleted,) = check_payloads(cli, scanned, "delete", "--all")
        assert deleted["records_removed"] == 4

    def test_omitting_inputs_leaves_the_selection_unspecified(self, tmp_path: Path) -> None:
        selection = _record_selection(
            cwd=PathInput(tmp_path),
            artifacts=None,
            directory=None,
            fileset=None,
            files_from=None,
            match=None,
            all_records=False,
        )

        assert selection.unwrap() is None

    @pytest.mark.parametrize("policy", [None, PairSelectionPolicy.target])
    def test_keeps_the_requested_fileset_and_optional_policy_for_resolution(
        self, tmp_path: Path, policy: PairSelectionPolicy | None
    ) -> None:
        fileset = FilesetName("changes")
        selection = _record_selection(
            cwd=PathInput(tmp_path),
            artifacts=None,
            directory=None,
            fileset=[fileset],
            files_from=None,
            match=None if policy is None else [policy],
            all_records=False,
        )

        assert selection.unwrap() == RecordSelection(files=fileset, policy=policy)

    @pytest.mark.parametrize("processing", [False, True])
    def test_only_processing_can_override_the_policy_without_a_direct_selection(
        self, tmp_path: Path, processing: bool
    ) -> None:
        selection = _record_selection(
            cwd=PathInput(tmp_path),
            artifacts=None,
            directory=None,
            fileset=None,
            files_from=None,
            match=[PairSelectionPolicy.both],
            all_records=False,
            processing=processing,
        )

        if processing:
            assert selection.unwrap() == RecordSelection(files=None, policy=PairSelectionPolicy.both)
        else:
            assert selection.is_err(cli_errors.InvalidArguments)

    def test_conflict_precedes_reading_stdin(self, tmp_path: Path, mocker: MockerFixture) -> None:
        stdin = mocker.patch.object(sys, "stdin")

        result = _record_selection(
            cwd=PathInput(tmp_path),
            artifacts=None,
            directory=None,
            fileset=[FilesetName("changes")],
            files_from=["-"],
            match=[PairSelectionPolicy.source],
            all_records=False,
        )

        assert result.is_err(cli_errors.InvalidArguments)
        stdin.buffer.read.assert_not_called()


@pytest.fixture
def action_checks(tmp_path: Path, scanned: list[str]) -> list[str]:
    path = tmp_path / "depmesh.toml"
    custom = """statuses = { pending = "No result.", suspected = "Review needed.", passed = "OK.", failed = "Error." }
processors.start.kind = "constant"
processors.start.input = ["pending"]
processors.start.output = ["suspected"]
processors.review.kind = "action_request"
processors.review.input = ["suspected"]
processors.review.output = ["passed", "pending"]
processors.review.text = "Review {status} for {source} and {target}. Evidence [{report}]"
"""
    path.write_text(path.read_text().replace(CHECK_STATUSES, custom, 1))
    return scanned


class TestProcessChecks:
    @pytest.fixture
    def automatic(self, tmp_path: Path, scanned: list[str]) -> list[str]:
        path = tmp_path / "depmesh.toml"
        custom = """statuses = { pending = "No result.", suspected = "Review needed.", passed = "OK." }
processors.start = { kind = "constant", input = ["pending"], output = ["suspected"], batch_by = "frontier" }
processors.finish = { kind = "constant", input = ["suspected"], output = ["passed"], batch_by = "frontier" }"""
        path.write_text(path.read_text().replace(CHECK_STATUSES, custom, 1))
        return scanned

    def test_group_help_lists_process(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["checks", "--help"])

        assert result.exit_code == 0
        assert "process" in result.stdout.partition("Commands")[2].split()

    @pytest.mark.parametrize(
        "arguments",
        [
            ["--at-most", "0"],
            ["--at-most", "1.5"],
            ["--max-dispatches", "-1"],
            ["--max-dispatches", "0"],
            ["--launch-window", "0s"],
            ["--launch-window", "-1s"],
            ["--launch-window", "1"],
            ["--launch-window", "1ns"],
            ["--stop-on", "passed"],
            ["--jobs", "0"],
            ["--jobs", "-1"],
            ["--jobs", "1.5"],
            ["--status", "pending"],
            ["--record", "1"],
            ["--outdated"],
            ["--show-records"],
        ],
    )
    def test_rejects_malformed_bounds_and_unsupported_options(self, cli: click.Command, arguments: list[str]) -> None:
        result = CliRunner().invoke(cli, ["-p", "automation", "checks", "process", "--context", "test", *arguments])

        assert result.exit_code == 2
        assert not result.stdout
        assert arguments[0] in result.stderr

    @pytest.mark.parametrize(
        "arguments",
        [
            [],
            ["--jobs", "2"],
            ["--all", "--frontier"],
            ["--all", "--at-most", "1"],
            ["--all", "--max-dispatches", "2"],
            ["--all", "--launch-window", "1m"],
            ["--scan"],
            ["--all", "--match", "both"],
        ],
    )
    def test_rejects_invalid_requests_before_reading_stdin_or_writing_records(
        self, cli: click.Command, automatic: list[str], arguments: list[str]
    ) -> None:
        before = check_payloads(cli, automatic, "query")
        args = [*automatic, "-p", "automation", "checks", "process", "--context", "test", *arguments]
        result = CliRunner().invoke(cli, [*args, "--files-from", "-", "--match", "source"], input=b"\xff")

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "invalid_arguments")
        assert check_payloads(cli, automatic, "query") == before

    def test_dispatch_budget_splits_second_batch_and_next_invocation_resumes(
        self, cli: click.Command, automatic: list[str], tmp_path: Path
    ) -> None:
        args = ["--check", "audit"]
        first, second = check_payloads(cli, automatic, "query", *args)
        (tmp_path / "src/b.py").write_text("changed since scan")

        limited = check_payloads(cli, automatic, "process", *args, "--at-most", "2", "--max-dispatches", "3")

        assert limited == [
            {
                "type": "check_process",
                "frontier_size": 1,
                "records_processed": 2,
                "dispatches": 3,
                "batches": 2,
                "content": None,
            },
            {
                "type": "check_summary",
                "checks": [{"check": "audit", "pairs": 2, "statuses": {"suspected": 1, "passed": 1}}],
                "pairs": 2,
                "statuses": {"suspected": 1, "passed": 1},
                "content": None,
            },
        ]
        assert check_payloads(cli, automatic, "query", *args, "--order-by", "record_id") == [
            {**first, "status": "passed"},
            {**second, "status": "suspected"},
        ]
        resumed, summary = check_payloads(cli, automatic, "process", *args, "--all")
        assert resumed["frontier_size"] == 0
        assert (resumed["records_processed"], resumed["dispatches"], resumed["batches"]) == (1, 1, 1)
        assert summary["statuses"] == {"passed": 2}
        assert check_payloads(cli, automatic, "query", *args) == [
            {**row, "status": "passed"} for row in (first, second)
        ]
        assert check_payloads(cli, automatic, "query", "--outdated") == []

    def test_empty_context_completes_without_scanning_or_changing_another_context(
        self, cli: click.Command, automatic: list[str]
    ) -> None:
        before = check_payloads(cli, automatic, "query")
        result, summary = check_payloads(cli, automatic, "process", "--all", context="other")

        assert result["frontier_size"] == 0
        assert (result["records_processed"], result["dispatches"], result["batches"]) == (0, 0, 0)
        assert summary["type"] == "check_summary"
        assert summary["checks"] == [
            {"check": "audit", "pairs": 0, "statuses": {}},
            {"check": "review", "pairs": 0, "statuses": {}},
        ]
        assert check_payloads(cli, automatic, "query", context="other") == []
        assert check_payloads(cli, automatic, "query") == before

    @staticmethod
    @pytest.mark.parametrize(
        ("selection", "indices"),
        [
            ([], [1]),
            (["--match", "target"], []),
            (["--fileset", "tests"], []),
            (["--fileset", "tests", "--match", "target"], [0, 1]),
            (["--fileset", "changes", "--match", "source"], [1]),
            (["--fileset", "sources", "--match", "source"], [0, 1]),
            (["--files-from", "-"], [0]),
            (["@/tests/test_b.py", "--match", "target"], [1]),
            (["--directory", "@/src"], [0, 1]),
            (["-r", "links"], []),
        ],
    )
    def test_all_advances_only_the_selected_records(
        cli: click.Command, automatic: list[str], tmp_path: Path, selection: list[str], indices: list[int]
    ) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text(path.read_text().replace("[checks.audit]", '[checks.audit]\nfiles = "changes"'))
        before = check_payloads(cli, automatic, "query")
        args = ["process", "--all", "--check", "audit", *selection]
        result, summary = check_payloads(cli, automatic, *args, stdin=b"src/a.py\n")

        assert result["frontier_size"] == 0
        assert result["records_processed"] == len(indices)
        assert summary["pairs"] == len(indices)
        assert summary["statuses"] == ({"passed": len(indices)} if indices else {})
        assert check_payloads(cli, automatic, "query", "--order-by", "record_id") == [
            {**row, "status": "passed"} if i in indices else row for i, row in enumerate(before)
        ]

    @staticmethod
    @pytest.mark.parametrize(
        ("selection", "uses_command"),
        [([], True), (["@/src/b.py"], False), (["--fileset", "changes"], True), (["--files-from", "-"], False)],
    )
    def test_scan_discovers_missing_files_and_keeps_unselected_pairs_pending(
        cli: click.Command, automatic: list[str], tmp_path: Path, selection: list[str], uses_command: bool
    ) -> None:
        path = tmp_path / "depmesh.toml"
        configured = "unused" if selection else "changes"
        config = path.read_text().replace("[checks.audit]", f'[checks.audit]\nfiles = "{configured}"')
        config = config.replace(
            "print('src/b.py')", "from pathlib import Path; Path('ran').touch(exist_ok=False); print('src/b.py')"
        )
        path.write_text(config + '\n[filesets.unused]\ncommand = ["./unused"]\n')
        (tmp_path / "src/b.py").unlink()
        args = ["process", "--scan", "--all", "--check", "audit", *selection]

        result, summary = check_payloads(cli, automatic, *args, stdin=b"src/b.py\n", context="other")

        assert (result["type"], result["frontier_size"], result["records_processed"]) == ("check_process", 0, 1)
        assert summary["type"] == "check_summary"
        assert summary["checks"] == [{"check": "audit", "pairs": 1, "statuses": {"passed": 1}}]
        rows = check_payloads(cli, automatic, "query", "--order-by", "source", context="other")
        assert [(row["check"], row["source"], row["source_state"], row["status"]) for row in rows] == [
            ("audit", "@/src/a.py", "present", "pending"),
            ("audit", "@/src/b.py", "missing", "passed"),
        ]
        assert (tmp_path / "ran").exists() is uses_command

    def test_scan_with_an_empty_selection_still_records_all_pairs(
        self, cli: click.Command, automatic: list[str]
    ) -> None:
        result, summary = check_payloads(
            cli, automatic, "process", "--scan", "--all", "--files-from", "-", stdin=b"", context="other"
        )

        assert (result["frontier_size"], result["records_processed"]) == (0, 0)
        assert summary["checks"] == [
            {"check": "audit", "pairs": 0, "statuses": {}},
            {"check": "review", "pairs": 0, "statuses": {}},
        ]
        rows = check_payloads(cli, automatic, "query", context="other")
        assert [(row["check"], row["source"], row["status"]) for row in rows] == [
            ("audit", "@/src/a.py", "pending"),
            ("audit", "@/src/b.py", "pending"),
            ("review", "@/src/a.py", "pending"),
            ("review", "@/src/b.py", "pending"),
        ]

    def test_policy_override_without_configured_files_remains_unrestricted(
        self, cli: click.Command, automatic: list[str]
    ) -> None:
        result, summary = check_payloads(cli, automatic, "process", "--all", "--match", "both", "--check", "audit")

        assert (result["frontier_size"], result["records_processed"]) == (0, 2)
        assert summary["checks"] == [{"check": "audit", "pairs": 2, "statuses": {"passed": 2}}]

    @pytest.mark.parametrize("protocol", ["human", "llm"])
    def test_text_follows_the_counts_with_a_summary_of_selected_records(
        self, cli: click.Command, automatic: list[str], protocol: str
    ) -> None:
        args = [*automatic, "-p", protocol, "checks", "process", "--context", "test", "--check", "audit", "--all"]

        result = CliRunner().invoke(cli, [*args, "--scan", "@/src/a.py"])

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        assert result.stdout.index("Frontier size") < result.stdout.index("passed=1")
        assert ["Total", "1", "passed=1"] in [line.split() for line in result.stdout.splitlines()]
        assert "Files examined" not in result.stdout
        if protocol == "llm":
            assert [line for line in result.stdout.splitlines() if line.startswith("type=")] == [
                "type=check_process",
                "type=check_summary",
            ]

    def test_launch_window_alone_bounds_processing_with_a_compound_duration(
        self, cli: click.Command, automatic: list[str], mocker: MockerFixture
    ) -> None:
        process = mocker.spy(commands, "process_checks")

        result, _ = check_payloads(cli, automatic, "process", "--check", "audit", "--launch-window", "1m0.5s")

        assert process.call_args is not None
        assert process.call_args.kwargs["limits"].launch_window == timedelta(seconds=60.5)
        assert result["frontier_size"] == 0
        assert (result["records_processed"], result["dispatches"], result["batches"]) == (2, 4, 2)

    def test_at_most_limits_distinct_records_across_both_stages(
        self, cli: click.Command, automatic: list[str]
    ) -> None:
        first, second = check_payloads(cli, automatic, "query", "--check", "audit")

        result, _ = check_payloads(cli, automatic, "process", "--check", "audit", "--at-most", "1")

        assert result["frontier_size"] == 1
        assert (result["records_processed"], result["dispatches"]) == (1, 2)
        assert check_payloads(cli, automatic, "query", "--check", "audit", "--order-by", "record_id") == [
            {**first, "status": "passed"},
            second,
        ]

    def test_frontier_limits_dispatch_to_initial_prerequisites(
        self, cli: click.Command, dependent_checks: list[str], tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        finish = 'processors.finish = {kind = "constant", input = ["pending"], output = ["passed"]}'
        path.write_text(path.read_text().replace(CHECK_STATUSES, f"{STATUS_TABLE}\n{finish}"))
        audit_a, audit_b, review_a, review_b = check_payloads(cli, dependent_checks, "query")

        result, summary = check_payloads(cli, dependent_checks, "process", "--frontier", "--jobs", "2")

        assert result["frontier_size"] == 2
        assert summary["checks"] == [
            {"check": "audit", "pairs": 2, "statuses": {"pending": 2}},
            {"check": "review", "pairs": 2, "statuses": {"passed": 2}},
        ]
        assert check_payloads(cli, dependent_checks, "query", "--order-by", "record_id") == [
            audit_a,
            audit_b,
            {**review_a, "status": "passed"},
            {**review_b, "status": "passed"},
        ]

    def test_dispatch_bound_allows_automatic_cycles_to_resume(
        self, cli: click.Command, automatic: list[str], tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text(path.read_text().replace('output = ["passed"]', 'output = ["pending"]'))
        args = ["process", "--check", "audit", "@/src/a.py", "--max-dispatches", "3"]

        for status in ("suspected", "pending"):
            result, summary = check_payloads(cli, automatic, *args)

            assert result["frontier_size"] == 1
            assert (result["records_processed"], result["dispatches"], result["batches"]) == (1, 3, 3)
            assert summary["statuses"] == {status: 1}

    def test_removed_status_fails_processing_but_remains_queryable(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        check_payloads(cli, scanned, "mark", "failed", "--check", "audit", "@/src/a.py")
        before = check_payloads(cli, scanned, "query", "--order-by", "record_id")
        path = tmp_path / "depmesh.toml"
        path.write_text(path.read_text().replace(', failed = "Failed."', "").replace(', "failed"', ""))
        options = [*scanned, "-p", "automation", "checks", "process", "--context", "test", "--all"]

        result = CliRunner().invoke(cli, options)

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "status_not_allowed")
        assert (error["check"], error["status"]) == ("audit", "failed")
        assert check_payloads(cli, scanned, "query", "--order-by", "record_id") == before

    def test_action_request_takes_priority_over_combined_limits(
        self, cli: click.Command, action_checks: list[str]
    ) -> None:
        first, second = check_payloads(cli, action_checks, "query", "--check", "audit")
        args = [
            "process",
            "--check",
            "audit",
            "--frontier",
            "--at-most",
            "1",
            "--max-dispatches",
            "1",
            "--launch-window",
            "1m",
            "--jobs",
            "2",
        ]
        result, summary, request = check_payloads(cli, action_checks, *args)

        assert result["frontier_size"] == 2
        assert result["dispatches"] == 1
        assert summary["statuses"] == {"pending": 1, "suspected": 1}
        assert request["type"] == "action_request"
        assert request["content"] == "Review suspected for @/src/a.py and @/tests/test_a.py. Evidence []"
        assert request["transitions"] == ["passed", "pending"]
        assert check_payloads(cli, action_checks, "query", "--check", "audit", "--order-by", "record_id") == [
            {**first, "status": "suspected"},
            second,
        ]

    def test_returns_only_the_first_pending_request_and_preserves_it_on_retry(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        before = check_payloads(cli, scanned, "query")
        first_id = before[0]["record_id"]
        cells = check_payloads(cli, scanned, "process", "--frontier")

        result, summary, request = cells
        assert result == {
            "type": "check_process",
            "frontier_size": 4,
            "records_processed": 0,
            "dispatches": 0,
            "batches": 0,
            "content": None,
        }
        assert summary["type"] == "check_summary"
        assert summary["statuses"] == {"pending": 4}
        assert request["type"] == "action_request"
        assert isinstance(first_id, int)
        assert ActionRequestId(str(request["action_request_id"])).number > 0
        assert request["content"] == f"Review audit {first_id} for @/src/a.py and @/tests/test_a.py."
        assert request["transitions"] == ["passed", "failed"]
        assert check_payloads(cli, scanned, "process", "--frontier") == cells
        assert check_payloads(cli, scanned, "query") == before

    def test_equivalent_paths_filters_and_limits_reuse_the_request(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path / "src")
        first = check_payloads(
            cli,
            scanned,
            "process",
            "--check",
            "review",
            "--check",
            "audit",
            "-r",
            "tests",
            "--launch-window",
            "1m",
            "b.py",
            "./a.py",
            "a.py",
        )

        repeated = check_payloads(
            cli,
            scanned,
            "process",
            "--jobs",
            "1",
            "--check",
            "audit",
            "--check",
            "review",
            "--check",
            "audit",
            "--relation",
            "tests",
            "--launch-window",
            "60s",
            "--files-from",
            "-",
            stdin=b"src/./a.py\n@/src/b.py\nsrc/b.py\n",
        )

        assert first[-1]["type"] == "action_request"
        assert repeated == first

    @pytest.mark.parametrize(
        "options",
        [
            ["--frontier"],
            ["--at-most", "1"],
            ["--max-dispatches", "2"],
            ["--launch-window", "1m"],
            ["--all", "--jobs", "2"],
            ["--all", "--scan"],
            ["--all", "--check", "audit"],
            ["--all", "-r", "tests"],
            ["--all", "--match", "source"],
            ["--all", "--fileset", "sources"],
            ["--all", "--directory", "@/src"],
            ["--all", "@/src/a.py"],
        ],
    )
    def test_changed_arguments_replace_the_request_only_for_the_same_record(
        self, cli: click.Command, scanned: list[str], options: list[str]
    ) -> None:
        _, _, original = check_payloads(cli, scanned, "process", "--all")
        other = check_payloads(cli, scanned, "process", "--all", "@/src/b.py")

        _, _, replacement = check_payloads(cli, scanned, "process", *options)

        assert replacement["content"] == original["content"]
        assert replacement["action_request_id"] != original["action_request_id"]
        assert check_payloads(cli, scanned, "process", *options)[-1] == replacement
        assert check_payloads(cli, scanned, "process", "--all", "@/src/b.py") == other

    @pytest.fixture
    def command_processors(self, tmp_path: Path, scanned: list[str]) -> list[str]:
        path = tmp_path / "depmesh.toml"
        start = [sys.executable, "assess.py", "check $HOME", ""]
        finish = [sys.executable, "review.py"]
        custom = f"""statuses = {{ pending = "No result.", suspected = "Review needed.", passed = "OK." }}
processors.start.kind = "command"
processors.start.command = {json.dumps(start)}
processors.start.input = ["pending"]
processors.start.output = ["passed", "suspected"]
processors.start.batch_by = "frontier"
processors.finish.kind = "command"
processors.finish.command = {json.dumps(finish)}
processors.finish.input = ["suspected"]
processors.finish.output = ["passed"]
processors.finish.batch_by = "frontier"
"""
        path.write_text(path.read_text().replace(CHECK_STATUSES, custom, 1))
        return scanned

    @pytest.mark.parametrize(("options", "jobs"), [([], 1), (["--jobs", "2"], 2)])
    def test_runs_one_command_by_default_and_drains_overlapping_commands_before_the_request(
        self, cli: click.Command, tmp_path: Path, action_checks: list[str], options: list[str], jobs: int
    ) -> None:
        path = tmp_path / "depmesh.toml"
        settings = f"""processors.start.kind = "command"
processors.start.command = {json.dumps([sys.executable, "assess.py"])}
processors.start.batch_by = "pair"
processors.start.timeout = "5s"
"""
        path.write_text(path.read_text().replace('processors.start.kind = "constant"', settings))
        (tmp_path / "assess.py").write_text(
            f"""import json
import sys
import time
from pathlib import Path

record = json.load(sys.stdin)
Path(str(record["record_id"]) + ".ready").touch()
while len(list(Path().glob("*.ready"))) < {jobs}:
    time.sleep(0.01)
print(json.dumps(dict(record_id=record["record_id"], status="suspected")))
""",
            encoding="utf-8",
        )
        args = ["--check", "audit"]

        result, _, request = check_payloads(cli, action_checks, "process", *args, "--all", *options)

        assert result["frontier_size"] == 2
        assert (result["records_processed"], result["dispatches"], result["batches"]) == (jobs, jobs, jobs)
        stopped = check_payloads(cli, action_checks, "query", *args, "--status", "suspected")
        assert len(stopped) == jobs
        assert request["type"] == "action_request"
        assert str(stopped[0]["source"]) in str(request["content"])

    def test_mixed_command_batch_stops_and_resumes_with_each_records_report(
        self, cli: click.Command, tmp_path: Path, command_processors: list[str]
    ) -> None:
        for module in "cde":
            touch(tmp_path / f"src/{module}.py")
            touch(tmp_path / f"tests/test_{module}.py")
        args = ["--check", "audit"]
        check_payloads(cli, command_processors, "scan", *args)
        before = check_payloads(cli, command_processors, "query", *args)
        (tmp_path / "assess.py").write_text(
            r"""import json
import sys

assert sys.argv[1:] == ["check $HOME", ""]
for line in reversed(list(sys.stdin.buffer)):
    record = json.loads(line)
    decision = {"record_id": record["record_id"], "status": "passed"}
    if record["source"] in ("@/src/b.py", "@/src/e.py"):
        decision.update(status="suspected", report="Résumé\n" + record["source"])
    print(json.dumps(decision, ensure_ascii=False))
""",
            encoding="utf-8",
        )

        limited, _ = check_payloads(cli, command_processors, "process", *args, "--max-dispatches", "5")

        assert limited["frontier_size"] == 2
        assert (limited["records_processed"], limited["dispatches"], limited["batches"]) == (5, 5, 1)
        assert check_payloads(cli, command_processors, "query", *args, "--status", "passed") == [
            {**before[i], "status": "passed"} for i in (0, 2, 3)
        ]
        (tmp_path / "review.py").write_text(
            """import json
import sys
from pathlib import Path

data = sys.stdin.buffer.read()
Path("review.jsonl").write_bytes(data)
first, second = map(json.loads, data.splitlines())
print(json.dumps({"record_id": second["record_id"], "status": "passed", "report": ""}))
print(json.dumps({"record_id": first["record_id"], "status": "passed"}), end="")
""",
            encoding="utf-8",
        )

        resumed, _ = check_payloads(cli, command_processors, "process", *args, "--all")

        assert resumed["frontier_size"] == 0
        assert (resumed["records_processed"], resumed["dispatches"], resumed["batches"]) == (2, 2, 1)
        review = json_lines((tmp_path / "review.jsonl").read_text(encoding="utf-8"))
        assert [(row["record_id"], row["status"], row["report"]) for row in review] == [
            (before[1]["record_id"], "suspected", "Résumé\n@/src/b.py"),
            (before[4]["record_id"], "suspected", "Résumé\n@/src/e.py"),
        ]
        assert check_payloads(cli, command_processors, "query", *args, "--order-by", "record_id") == [
            {**row, "status": "passed", "report": report}
            for row, report in zip(before, [None, "Résumé\n@/src/b.py", None, None, ""], strict=True)
        ]

    def test_timeout_reports_the_first_id_and_leaves_the_batch_unchanged(
        self, cli: click.Command, tmp_path: Path, command_processors: list[str]
    ) -> None:
        path = tmp_path / "depmesh.toml"
        option = 'processors.start.timeout = "50ms"'
        path.write_text(path.read_text().replace("[checks.audit]", f"[checks.audit]\n{option}"))
        (tmp_path / "assess.py").write_text("import time\ntime.sleep(3)", encoding="utf-8")
        before = check_payloads(cli, command_processors, "query")
        options = [*command_processors, "-p", "automation", "checks", "process", "--context", "test", "--all"]

        result = CliRunner().invoke(cli, [*options, "--check", "audit"])

        assert result.exit_code == 3
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "processor_timed_out")
        assert (error["check"], error["processor"], error["record_id"]) == ("audit", "start", before[0]["record_id"])
        assert check_payloads(cli, command_processors, "query") == before

    def test_command_changes_a_file_and_only_unaffected_decisions_are_saved_before_rescan(
        self, cli: click.Command, tmp_path: Path, command_processors: list[str]
    ) -> None:
        args = ["--check", "audit"]
        first, stale = check_payloads(cli, command_processors, "query", *args)
        (tmp_path / "assess.py").write_text(
            """import json
import sys
from pathlib import Path

for line in sys.stdin:
    print(json.dumps({"record_id": json.loads(line)["record_id"], "status": "passed"}))
Path("tests/test_b.py").write_text("changed")
""",
            encoding="utf-8",
        )
        options = [*command_processors, "-p", "automation", "checks", "process", "--context", "test", "--all"]

        result = CliRunner().invoke(cli, [*options, *args])

        assert result.exit_code == 3
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"], error["record_id"]) == ("error", "stale_record", stale["record_id"])
        assert all(fragment in str(error["content"]) for fragment in ("checks process", "--scan", "--context"))
        assert check_payloads(cli, command_processors, "query", *args, "--order-by", "record_id") == [
            {**first, "status": "passed"},
            stale,
        ]
        resumed, summary = check_payloads(cli, command_processors, "process", *args, "--scan", "--all")
        assert (resumed["frontier_size"], resumed["records_processed"]) == (0, 1)
        assert summary["statuses"] == {"passed": 2}
        assert check_payloads(cli, command_processors, "query", *args, "--outdated") == [stale]
        (replacement,) = check_payloads(cli, command_processors, "query", *args, "--source", "@/src/b.py")
        assert replacement["record_id"] != stale["record_id"]

    def test_process_help_explains_codex_requirements(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["checks", "process", "--help"])

        assert result.exit_code == 0
        help_text = " ".join(result.stdout.split())
        assert "--launch-window" in help_text
        assert "--scan" in help_text
        assert all(fragment in help_text for fragment in ("codex_cli", "ephemeral", "codex on PATH", "timeout"))

    @pytest.fixture
    def codex_cli_processors(self, tmp_path: Path, scanned: list[str]) -> list[str]:
        path = tmp_path / "depmesh.toml"
        custom = """statuses = { pending = "No result.", suspected = "Review needed.", passed = "OK." }
processors.validate.kind = "codex_cli"
processors.validate.input = ["pending"]
processors.validate.output = ["passed", "suspected"]
processors.validate.batch_by = "frontier"
processors.validate.prompt = "Compare the tests with their sources."
processors.validate.model = "validator"
processors.review.kind = "depmesh.lib.processors.codex_cli"
processors.review.input = ["suspected"]
processors.review.output = ["passed"]
processors.review.prompt = "Review the evidence independently."
processors.review.model = "reviewer"
processors.review.reasoning_effort = "high"
"""
        path.write_text(path.read_text().replace(CHECK_STATUSES, custom, 1))
        return scanned

    def test_codex_cli_stops_on_a_candidate_then_resumes_only_that_record_with_its_report(
        self, cli: click.Command, tmp_path: Path, codex_cli_processors: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_codex(
            tmp_path,
            monkeypatch,
            r"""import json
records = json.loads(prompt.splitlines()[-1])["records"]
if "--model=validator" in args:
    assert "Compare the tests with their sources." in prompt
    first, second = records
    decisions = [
        dict(record_id=second["record_id"], status="suspected", report="Résumé\nCheck b.py."),
        dict(record_id=first["record_id"], status="passed", report=None),
    ]
else:
    assert "--model=reviewer" in args and "--effort=high" in args
    assert "Review the evidence independently." in prompt
    (record,) = records
    assert record["status"] == "suspected"
    assert record["report"] == "Résumé\nCheck b.py."
    decisions = [dict(record_id=record["record_id"], status="passed", report=None)]
write_text(response, json.dumps(dict(decisions=decisions, error=None)))
""",
        )
        args = ["--check", "audit"]
        first, second = check_payloads(cli, codex_cli_processors, "query", *args)

        limited, _ = check_payloads(cli, codex_cli_processors, "process", *args, "--max-dispatches", "2")

        assert limited["frontier_size"] == 1
        assert (limited["dispatches"], limited["batches"]) == (2, 1)
        candidate = {**second, "status": "suspected", "report": "Résumé\nCheck b.py."}
        assert check_payloads(cli, codex_cli_processors, "query", *args, "--status", "suspected") == [candidate]

        resumed, _ = check_payloads(cli, codex_cli_processors, "process", *args, "--all")

        assert resumed["frontier_size"] == 0
        assert (resumed["records_processed"], resumed["dispatches"], resumed["batches"]) == (1, 1, 1)
        assert check_payloads(cli, codex_cli_processors, "query", *args, "--order-by", "record_id") == [
            {**first, "status": "passed"},
            {**candidate, "status": "passed"},
        ]

    def test_codex_cli_assessment_failure_reports_an_error_without_a_success_summary(
        self, cli: click.Command, tmp_path: Path, codex_cli_processors: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_codex(tmp_path, monkeypatch, """write_text(response, '{"decisions":[],"error":"Missing evidence."}')""")
        before = check_payloads(cli, codex_cli_processors, "query", "--check", "audit")
        args = [*codex_cli_processors, "-p", "automation", "checks", "process", "--context", "test", "--all"]

        result = CliRunner().invoke(cli, [*args, "--check", "audit"])

        assert result.exit_code == 3
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "assessment_failed")
        assert (error["check"], error["processor"], error["reason"]) == ("audit", "validate", "Missing evidence.")
        assert error["record_id"] == before[0]["record_id"]
        assert check_payloads(cli, codex_cli_processors, "query", "--check", "audit") == before


class TestCompleteActionRequest:
    @pytest.mark.parametrize("protocol", ["human", "llm"])
    def test_printed_completion_commands_work_with_custom_paths_and_statuses(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, protocol: str
    ) -> None:
        path = tmp_path / "custom rules.toml"
        status = "-needs review"
        config = Path(scanned[1]).read_text()
        path.write_text(config.replace("failed =", f'"{status}" =').replace('"failed"', f'"{status}"'))
        options = ["--config", str(path), "--cache-dir", str(tmp_path / "reviewer's cache")]
        args = [*options, "-p", protocol, "checks", "process", "--context", "review", "--scan", "--all"]

        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 0, (result.exception, result.stdout)
        assert not result.stderr
        assert result.stdout.index("Frontier size") < result.stdout.index("pending=2")
        assert result.stdout.index("pending=2") < result.stdout.index("Review audit")
        if protocol == "llm":
            assert [line for line in result.stdout.splitlines() if line.startswith("type=")] == [
                "type=check_process",
                "type=check_summary",
                "type=action_request",
            ]
        commands = [shlex.split(line) for line in result.stdout.splitlines() if " complete-action-request " in line]
        assert len(commands) == 2
        for command, destination in zip(commands, ["passed", status], strict=True):
            assert command[0] == "depmesh"
            assert command[-1] == destination
            if protocol == "llm":
                assert "-p" in command and command[command.index("-p") + 1] == "llm"

        first, *others = check_payloads(cli, options, "query", context="review")
        repeated = check_payloads(cli, options, "process", "--all", "--scan", context="review")
        assert repeated[-1]["action_request_id"] == commands[0][-2]
        completed = CliRunner().invoke(cli, commands[1][1:])
        assert completed.exit_code == 0, (completed.exception, completed.stdout, completed.stderr)
        assert not completed.stderr
        assert completed.stdout.index("records_changed") < completed.stdout.index("Frontier size")
        assert f"Review audit {others[0]['record_id']} for @/src/b.py" in completed.stdout
        if protocol == "llm":
            assert [line for line in completed.stdout.splitlines() if line.startswith("type=")] == [
                "type=check_mark",
                "type=check_process",
                "type=check_summary",
                "type=action_request",
            ]
        assert check_payloads(cli, options, "query", "--order-by", "record_id", context="review") == [
            {**first, "status": status},
            *others,
        ]

    @pytest.mark.parametrize(
        ("arguments", "expected_status", "expected_report"),
        [
            (["passed"], "passed", "Evidence for {target}\nRésumé"),
            (["passed", "--report", ""], "passed", ""),
            (["passed", "--report", "-"], "passed", " Revised résumé\r\n"),
            (["pending"], "pending", None),
        ],
    )
    def test_no_continue_updates_only_the_requested_record_in_its_own_context(
        self,
        cli: click.Command,
        action_checks: list[str],
        arguments: list[str],
        expected_status: str,
        expected_report: str | None,
    ) -> None:
        context = " Another context "
        args = ["--check", "audit"]
        original = check_payloads(cli, action_checks, "query")
        check_payloads(cli, action_checks, "scan", *args, context=context)
        report = "Evidence for {target}\nRésumé"
        check_payloads(cli, action_checks, "mark", "suspected", "@/src/a.py", "--report", report, context=context)
        in_order = ["query", "--order-by", "record_id"]
        first, second = check_payloads(cli, action_checks, *in_order, context=context)
        counts, _, request = check_payloads(cli, action_checks, "process", "--all", context=context)
        assert counts["dispatches"] == 0
        assert request["type"] == "action_request"
        assert request["content"] == f"Review suspected for @/src/a.py and @/tests/test_a.py. Evidence [{report}]"
        request_id = str(request["action_request_id"])
        options = [*action_checks, "-p", "automation", "complete-action-request", request_id, "--no-continue"]

        result = CliRunner().invoke(cli, [*options, *arguments], input=" Revised résumé\r\n".encode())

        assert result.exit_code == 0, (result.exception, result.stdout)
        assert not result.stderr
        assert cell_payloads(json_lines(result.stdout)) == [
            {"type": "check_mark", "content": None, "records_changed": 1}
        ]
        assert check_payloads(cli, action_checks, *in_order, context=context) == [
            {**first, "status": expected_status, "report": expected_report},
            second,
        ]
        assert check_payloads(cli, action_checks, "query") == original

    def test_only_the_replacement_can_continue_with_its_own_selection(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        before = check_payloads(cli, scanned, "query")
        _, _, original = check_payloads(cli, scanned, "process", "--all")
        _, _, replacement = check_payloads(cli, scanned, "process", "--all", "--check", "audit", "@/src/a.py")
        options = [*scanned, "-p", "automation", "complete-action-request"]

        rejected = CliRunner().invoke(cli, [*options, str(original["action_request_id"]), "failed"])

        assert rejected.exit_code == 1
        (error,) = cell_payloads(json_lines(rejected.stdout))
        assert error["code"] == "action_request_unavailable"
        assert check_payloads(cli, scanned, "query") == before

        completed = CliRunner().invoke(cli, [*options, str(replacement["action_request_id"]), "passed"])

        assert completed.exit_code == 0, completed.stdout
        marked, counts, summary = cell_payloads(json_lines(completed.stdout))
        assert marked == {"type": "check_mark", "records_changed": 1, "content": None}
        assert counts["frontier_size"] == 0
        assert summary["checks"] == [{"check": "audit", "pairs": 1, "statuses": {"passed": 1}}]
        assert check_payloads(cli, scanned, "query", "--order-by", "record_id") == [
            {**before[0], "status": "passed"},
            *before[1:],
        ]

    def test_continuation_reuses_stdin_paths_with_fresh_processing_limits(
        self, cli: click.Command, action_checks: list[str]
    ) -> None:
        context = " Another context "
        args = [
            "process",
            "--scan",
            "--check",
            "audit",
            "--files-from",
            "-",
            "--match",
            "target",
            "--frontier",
            "--at-most",
            "1",
            "--max-dispatches",
            "1",
            "--launch-window",
            "1m",
        ]
        initial, _, request = check_payloads(
            cli, action_checks, *args, context=context, stdin=b"tests/test_a.py\ntests/test_b.py\n"
        )
        assert initial["dispatches"] == 1
        options = [*action_checks, "-p", "automation", "complete-action-request"]
        report = "Check completed.\n"

        completed = CliRunner().invoke(
            cli, [*options, str(request["action_request_id"]), "passed", "--report", "-"], input=report
        )

        assert completed.exit_code == 0, completed.stdout
        marked, counts, summary, following = cell_payloads(json_lines(completed.stdout))
        assert marked == {"type": "check_mark", "content": None, "records_changed": 1}
        assert (counts["frontier_size"], counts["records_processed"], counts["dispatches"]) == (1, 1, 1)
        assert summary["checks"] == [{"check": "audit", "pairs": 2, "statuses": {"passed": 1, "suspected": 1}}]
        assert following["type"] == "action_request"
        assert following["action_request_id"] != request["action_request_id"]
        assert "@/src/b.py" in str(following["content"])
        rows = check_payloads(cli, action_checks, "query", "--order-by", "record_id", context=context)
        assert [(row["source"], row["status"], row["report"]) for row in rows] == [
            ("@/src/a.py", "passed", report),
            ("@/src/b.py", "suspected", None),
        ]

    def test_continuation_repeats_scan_and_resolves_named_filesets_again(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        _, _, request = check_payloads(cli, scanned, "process", "--all", "--scan", "--fileset", "changes")
        assert "@/src/b.py" in str(request["content"])
        touch(tmp_path / "src/c.py")
        touch(tmp_path / "tests/test_c.py")
        config = tmp_path / "depmesh.toml"
        config.write_text(config.read_text().replace("print('src/b.py')", "print('src/c.py')"))
        options = [*scanned, "-p", "automation", "complete-action-request", str(request["action_request_id"])]

        result = CliRunner().invoke(cli, [*options, "passed"])

        assert result.exit_code == 0, result.stdout
        _, counts, summary, following = cell_payloads(json_lines(result.stdout))
        assert counts["frontier_size"] == 2
        assert summary["statuses"] == {"pending": 2}
        assert "@/src/c.py" in str(following["content"])

    def test_continuation_failure_reports_the_saved_decision_and_consumes_the_request(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        _, _, request = check_payloads(cli, scanned, "process", "--all", "--check", "audit", "--fileset", "changes")
        config = tmp_path / "depmesh.toml"
        config.write_text(config.read_text().replace("print('src/b.py')", "raise SystemExit(7)"))
        options = [*scanned, "-p", "automation", "complete-action-request", str(request["action_request_id"])]

        result = CliRunner().invoke(cli, [*options, "passed"])

        assert result.exit_code == 3
        errors = cell_payloads(json_lines(result.stdout))
        assert all(cell["type"] == "error" for cell in errors)
        assert [cell["code"] for cell in errors] == ["fileset_command_failed", "action_request_continuation_failed"]
        assert errors[1]["action_request_id"] == request["action_request_id"]
        assert "checks process" in str(errors[1]["content"])
        (stored,) = check_payloads(cli, scanned, "query", "--status", "passed")
        assert (stored["check"], stored["source"]) == ("audit", "@/src/b.py")
        retry = CliRunner().invoke(cli, [*options, "failed", "--no-continue"])
        assert retry.exit_code == 1
        (error,) = cell_payloads(json_lines(retry.stdout))
        assert error["code"] == "action_request_unavailable"

    @pytest.mark.parametrize(
        "arguments",
        [
            [],
            ["AR-42-Q"],
            ["AR-42-Q", ""],
            ["AR-42-Q", "passed", "--context", "test"],
            ["42", "passed"],
            ["AR-42-A", "passed"],
        ],
    )
    def test_rejects_malformed_arguments_before_accessing_the_project(
        self, cli: click.Command, tmp_path: Path, arguments: list[str]
    ) -> None:
        options = ["--config", str(tmp_path / "absent.toml"), "-p", "automation", "complete-action-request"]

        result = CliRunner().invoke(cli, [*options, *arguments])

        assert result.exit_code == 2
        assert not result.stdout
        assert result.stderr

    @pytest.mark.parametrize(
        ("arguments", "exit_code", "code"),
        [
            (["failed"], 1, "action_request_status_not_allowed"),
            (["pending", "--report", "-"], 1, "invalid_arguments"),
            (["passed", "--report", "-"], 3, "report_read_failed"),
        ],
    )
    def test_rejects_invalid_transitions_and_reports_without_changing_records(
        self, cli: click.Command, action_checks: list[str], arguments: list[str], exit_code: int, code: str
    ) -> None:
        _, _, request = check_payloads(cli, action_checks, "process", "--check", "audit", "--all")
        before = check_payloads(cli, action_checks, "query")
        options = [*action_checks, "-p", "automation", "complete-action-request", str(request["action_request_id"])]

        result = CliRunner().invoke(cli, [*options, *arguments], input=b"\xff")

        assert result.exit_code == exit_code
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", code)
        assert check_payloads(cli, action_checks, "query") == before
        assert check_payloads(cli, action_checks, "process", "--check", "audit", "--all")[-1] == request

    def test_rejects_a_request_after_scan_replaces_its_pending_record(
        self, cli: click.Command, tmp_path: Path, scanned: list[str]
    ) -> None:
        _, _, request = check_payloads(cli, scanned, "process", "--all")
        (tmp_path / "src/a.py").write_text("changed")
        check_payloads(cli, scanned, "scan")
        before = check_payloads(cli, scanned, "query")
        outdated = check_payloads(cli, scanned, "query", "--outdated")
        options = [*scanned, "-p", "automation", "complete-action-request", str(request["action_request_id"])]

        result = CliRunner().invoke(cli, [*options, "passed"])

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "action_request_unavailable")
        assert check_payloads(cli, scanned, "query") == before
        assert check_payloads(cli, scanned, "query", "--outdated") == outdated


class TestSummarizeChecks:
    def test_counts_only_the_requested_context(self, cli: click.Command, scanned: list[str]) -> None:
        check_payloads(cli, scanned, "scan", "--check", "audit", context="other")
        check_payloads(cli, scanned, "mark", "failed", "--all", context="other")

        (summary,) = check_payloads(cli, scanned, "summary", context="other")
        (original,) = check_payloads(cli, scanned, "summary")

        assert summary["statuses"] == {"failed": 2}
        assert original["statuses"] == {"pending": 4}

    def test_group_help_lists_summary(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["checks", "--help"])

        assert result.exit_code == 0
        assert "summary" in result.stdout.partition("Commands")[2].split()

    @pytest.mark.parametrize(
        "arguments",
        [
            ["--fileset", "@/bad"],
            ["--limit", "1"],
            ["--frontier"],
            ["--if-current"],
            ["--fields", "check"],
            ["--order-by", "target"],
            ["--outdated"],
            ["--report", "details"],
            ["--all"],
            ["--record", "0"],
            ["--older-than", "0s"],
            ["--status", ""],
            ["--check", "2_bad"],
            ["--relation", "2_bad"],
        ],
    )
    def test_rejects_malformed_filters_and_unsupported_arguments(
        self, cli: click.Command, arguments: list[str]
    ) -> None:
        result = CliRunner().invoke(cli, ["-p", "automation", "checks", "summary", "--context", "test", *arguments])

        assert result.exit_code == 2
        assert not result.stdout
        assert arguments[0] in result.stderr

    def test_unfiltered_summary_counts_all_current_records_after_a_narrow_scan(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        (scan,) = check_payloads(cli, scanned, "scan", "--check", "audit")
        assert scan["pairs"] == 2
        check_payloads(cli, scanned, "mark", "failed", "--check", "audit", "@/src/b.py", "--report", "details")
        before = check_payloads(cli, scanned, "query")

        assert check_payloads(cli, scanned, "summary") == [
            {
                "type": "check_summary",
                "checks": [
                    {"check": "audit", "pairs": 2, "statuses": {"failed": 1, "pending": 1}},
                    {"check": "review", "pairs": 2, "statuses": {"pending": 2}},
                ],
                "pairs": 4,
                "statuses": {"failed": 1, "pending": 3},
                "content": None,
            }
        ]
        assert check_payloads(cli, scanned, "query") == before

    @pytest.mark.parametrize(
        ("filters", "checks"),
        [
            (["--fileset", "changes", "--check", "audit"], ["audit"]),
            (["@/tests/test_b.py"], ["audit", "review"]),
            (["@/src/b.py", "--match", "source", "--status", "failed"], ["audit", "review"]),
            (["--fileset", "changes", "--match", "source"], ["audit", "review"]),
            (["--directory", "@/tests", "--match", "both"], ["audit", "review"]),
            (["--check", "review", "-r", "tested_by"], ["review"]),
            (["--check", "review", "--check", "audit", "--status", "failed"], ["audit", "review"]),
            (["--source", "@/src/a.py", "--source", "@/src/missing.py"], ["audit", "review"]),
            (["--target", "@/tests/test_b.py", "--status", "pending"], ["audit", "review"]),
            (["--status", "unknown"], ["audit", "review"]),
            (["--relation", "links"], []),
        ],
    )
    def test_counts_the_same_records_as_an_unlimited_query(
        self, cli: click.Command, scanned: list[str], filters: list[str], checks: list[str]
    ) -> None:
        check_payloads(cli, scanned, "mark", "failed", "--check", "audit", "@/src/b.py")
        rows = check_payloads(cli, scanned, "query", *filters)
        expected = []
        for check in checks:
            statuses = Counter(row["status"] for row in rows if row["check"] == check)
            expected.append({"check": check, "pairs": statuses.total(), "statuses": dict(statuses)})

        assert check_payloads(cli, scanned, "summary", *filters) == [
            {
                "type": "check_summary",
                "checks": expected,
                "pairs": len(rows),
                "statuses": dict(Counter(row["status"] for row in rows)),
                "content": None,
            }
        ]

    def test_empty_stdin_keeps_participating_checks_with_zero_counts(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        (summary,) = check_payloads(cli, scanned, "summary", "--files-from", "-", "--match", "either", stdin=b"")

        assert summary["pairs"] == 0
        assert summary["statuses"] == {}
        assert summary["checks"] == [
            {"check": "audit", "pairs": 0, "statuses": {}},
            {"check": "review", "pairs": 0, "statuses": {}},
        ]

    def test_age_counts_only_unchanged_results(self, cli: click.Command, aged_results: list[str]) -> None:
        check_payloads(cli, aged_results, "mark", "failed", "--status", "failed", "--report", "initial")
        check_payloads(
            cli, aged_results, "mark", "failed", "--status", "failed", "--check", "review", "--report", "revised"
        )

        (summary,) = check_payloads(cli, aged_results, "summary", "--older-than", "1d12h")

        assert summary["checks"] == [
            {"check": "audit", "pairs": 1, "statuses": {"failed": 1}},
            {"check": "review", "pairs": 0, "statuses": {}},
        ]
        assert summary["pairs"] == 1
        assert summary["statuses"] == {"failed": 1}

    def test_repeated_record_ids_match_once_and_intersect_with_other_filters(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        first, _, review, _ = check_payloads(cli, scanned, "query")
        ids = ["--record", str(first["record_id"])] * 2 + ["--record", str(review["record_id"])]

        (summary,) = check_payloads(cli, scanned, "summary", *ids, "--check", "audit")

        assert summary["checks"] == [{"check": "audit", "pairs": 1, "statuses": {"pending": 1}}]

    def test_selection_error_emits_only_the_diagnostic(self, cli: click.Command, scanned: list[str]) -> None:
        args = [*scanned, "-p", "automation", "checks", "summary", "--context", "test", "--fileset", "missing"]
        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        expected = UnknownFilesetArgument(fileset=FilesetName("missing"))
        assert (error["type"], error["code"]) == ("error", expected.code)
        assert expected.format_message() in str(error["content"])


class TestRecordFields:
    @pytest.mark.parametrize("values", [None, []])
    def test_omitted_option_preserves_the_default(self, values: list[str] | None) -> None:
        assert _record_fields("--fields", values).unwrap() is None

    def test_trims_names_without_reordering_them(self) -> None:
        result = _record_fields("--fields", [" report , record_id, target_state "])

        assert result.unwrap() == (RecordField.report, RecordField.record_id, RecordField.target_state)

    @pytest.mark.parametrize(
        "values",
        [
            [" "],
            [",check"],
            ["check,"],
            ["check,,status"],
            ["status, status"],
            ["check", "status"],
            ["type"],
            ["Check"],
        ],
    )
    def test_rejects_the_whole_option(self, values: list[str]) -> None:
        (error,) = _record_fields("--order-by", values).unwrap_err()

        assert isinstance(error, cli_errors.InvalidArguments)
        assert "--order-by" in error.reason


class TestQueryChecks:
    def test_order_by_alone_keeps_full_records_and_breaks_ties_in_queue_order(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        audit_a, audit_b, review_a, review_b = check_payloads(cli, scanned, "query")
        check_payloads(cli, scanned, "mark", "passed", "--check", "audit")
        check_payloads(cli, scanned, "mark", "pending", "--check", "audit")

        rows = check_payloads(cli, scanned, "query", "--order-by", "target")

        assert rows == [review_a, audit_a, review_b, audit_b]

    def test_orders_pending_records_by_omitted_fields_before_limiting(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        before = check_payloads(cli, scanned, "query")
        options = ["--status", "pending", "--fields", "check, relation, report", "--order-by", "target, check"]

        rows = check_payloads(cli, scanned, "query", *options, "--limit", "2")

        assert rows == [
            {"type": "check_record", "check": name, "relation": "tests", "report": None, "content": None}
            for name in ("audit", "review")
        ]
        assert check_payloads(cli, scanned, "query") == before

    @pytest.mark.parametrize("protocol", ["human", "llm"])
    def test_text_shows_only_requested_columns_in_order(
        self, cli: click.Command, scanned: list[str], protocol: str
    ) -> None:
        args = [
            *scanned,
            "-p",
            protocol,
            "checks",
            "query",
            "--context",
            "test",
            "--fields",
            "target,check",
            "--check",
            "audit",
            "@/src/b.py",
        ]

        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 0, result.exception
        assert not result.stderr
        lines = result.stdout.splitlines()
        if protocol == "llm":
            assert "type=check_records" in lines
            lines = lines[lines.index("") + 1 : -1]
        assert [line.split() for line in lines if line] == [["target", "check"], ["@/tests/test_b.py", "audit"]]

    @pytest.mark.parametrize("option", ["--fields", "--order-by"])
    @pytest.mark.parametrize(
        "values", [[""], ["check, ,status"], ["check, check"], ["Target"], ["id"], ["check", "target"]]
    )
    def test_rejects_invalid_field_lists_before_reading_stdin(
        self, cli: click.Command, tmp_path: Path, option: str, values: list[str]
    ) -> None:
        write_project(tmp_path)
        options = ["--config", str(tmp_path / "depmesh.toml"), "-p", "automation"]
        fields = [part for value in values for part in (option, value)]
        args = [*options, "checks", "query", "--context", "test", "--files-from", "-", "--match", "either", *fields]

        result = CliRunner().invoke(cli, args, input=b"\xff")

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "invalid_arguments")
        assert option in str(error["content"])

    def test_rejects_invalid_fields_before_running_a_fileset_command(
        self, cli: click.Command, tmp_path: Path, scanned: list[str]
    ) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text(path.read_text().replace("print('src/b.py')", "from pathlib import Path; Path('ran').touch()"))
        args = [
            *scanned,
            "-p",
            "automation",
            "checks",
            "query",
            "--context",
            "test",
            "--fileset",
            "changes",
            "--match",
            "source",
        ]

        result = CliRunner().invoke(cli, [*args, "--fields", "unknown"])

        assert result.exit_code == 1
        assert not (tmp_path / "ran").exists()
        (error,) = cell_payloads(json_lines(result.stdout))
        assert error["code"] == "invalid_arguments"
        assert "unknown" in str(error["content"])

    @staticmethod
    @pytest.mark.parametrize(
        ("policy", "indices"),
        [("source", [0, 2]), ("target", [1, 3]), ("either", [0, 1, 2, 3]), ("both", [])],
    )
    def test_positional_artifacts_match_canonical_endpoints_in_queue_order(
        cli: click.Command,
        scanned: list[str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        policy: str,
        indices: list[int],
    ) -> None:
        monkeypatch.chdir(tmp_path / "src")
        rows = check_payloads(cli, scanned, "query")

        matches = check_payloads(cli, scanned, "query", "@/tests/test_b.py", "a.py", "./a.py", "--match", policy)

        assert matches == [rows[i] for i in indices]

    def test_stdin_paths_start_at_the_configuration_root(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path / "src")
        rows = check_payloads(cli, scanned, "query")
        paths = b"src/a.py\r\nsrc/./a.py\n@/tests/test_a.py"

        matches = check_payloads(cli, scanned, "query", "--files-from", "-", "--match", "both", stdin=paths)

        assert matches == [rows[0], rows[2]]

    @pytest.mark.parametrize(("directory", "policy"), [("@/src/", "source"), ("@/", "both")])
    def test_directory_matches_stored_paths_after_the_directory_disappears(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, directory: str, policy: str
    ) -> None:
        rows = check_payloads(cli, scanned, "query")
        (tmp_path / "src").rename(tmp_path / "moved")

        assert check_payloads(cli, scanned, "query", "--directory", directory, "--match", policy) == rows

    def test_direct_filesets_support_static_and_composed_selections_including_a_declared_all(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        with path.open("a") as config:
            config.write(
                '\n[filesets]\nall = "@/src/a.py"\n"v-2.changed" = "changes & sources"\n'
                'paired = "all | @/tests/test_a.py"\n'
            )
        rows = check_payloads(cli, scanned, "query")
        (tmp_path / "src/b.py").unlink()

        assert check_payloads(cli, scanned, "query", "--fileset", "all", "--match", "source") == [rows[0], rows[2]]
        assert check_payloads(cli, scanned, "query", "--fileset", "paired", "--match", "both") == [rows[0], rows[2]]
        assert check_payloads(cli, scanned, "query", "--fileset", "sources", "--match", "source") == [rows[0], rows[2]]
        assert check_payloads(cli, scanned, "query", "--fileset", "v-2.changed", "--match", "source") == [
            rows[1],
            rows[3],
        ]

    def test_direct_fileset_applies_across_checks_before_frontier_and_limit(
        self, cli: click.Command, dependent_checks: list[str]
    ) -> None:
        _, _, _, review_b = check_payloads(cli, dependent_checks, "query")
        filters = ["--fileset", "changes", "--match", "source", "--status", "pending", "--frontier", "--limit", "1"]

        assert check_payloads(cli, dependent_checks, "query", *filters) == [review_b]

    @pytest.mark.parametrize(
        "arguments",
        [
            ["--match", "source"],
            ["--files-from", "-", "--match", "both", "--match", "source"],
            ["@/src/a.py", "--directory", "@/src", "--match", "source"],
            ["--directory", "@/src", "--fileset", "changes", "--match", "source"],
            ["--files-from", "paths.txt", "--match", "either"],
        ],
    )
    def test_rejects_missing_or_conflicting_selection_arguments(
        self, cli: click.Command, scanned: list[str], arguments: list[str]
    ) -> None:
        result = CliRunner().invoke(
            cli, [*scanned, "-p", "automation", "checks", "query", "--context", "test", *arguments], input=b"\xff"
        )

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "invalid_arguments")
        assert "--all" not in str(error["content"])

    @pytest.mark.parametrize("name", ["Changes", "all"])
    def test_direct_fileset_must_be_declared(self, cli: click.Command, scanned: list[str], name: str) -> None:
        selection = ["--fileset", name, "--match", "source"]

        result = CliRunner().invoke(
            cli, [*scanned, "-p", "automation", "checks", "query", "--context", "test", *selection]
        )

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        expected = UnknownFilesetArgument(fileset=FilesetName(name))
        assert (error["type"], error["code"], error["fileset"]) == ("error", expected.code, name)
        assert expected.format_message() in str(error["content"])
        assert "filesets list" in str(error["content"])

    def test_outdated_rejects_frontier_even_when_no_records_are_obsolete(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        result = CliRunner().invoke(
            cli, [*scanned, "-p", "automation", "checks", "query", "--context", "test", "--outdated", "--frontier"]
        )

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "invalid_arguments")
        assert "--outdated" in str(error["content"])
        assert "--frontier" in str(error["content"])

    def test_frontier_applies_active_prerequisites_before_the_pending_limit(
        self, cli: click.Command, dependent_checks: list[str]
    ) -> None:
        audit_a, audit_b, review_a, review_b = check_payloads(cli, dependent_checks, "query")

        limited = check_payloads(cli, dependent_checks, "query", "--status", "pending", "--frontier", "--limit", "1")

        assert limited == [review_a]
        assert check_payloads(cli, dependent_checks, "query", "--check", "audit", "--frontier") == [audit_a, audit_b]
        assert check_payloads(cli, dependent_checks, "query") == [audit_a, audit_b, review_a, review_b]

    def test_frontier_treats_exactly_the_matching_statuses_as_unresolved(
        self, cli: click.Command, dependent_checks: list[str]
    ) -> None:
        audit_a, _, review_a, review_b = check_payloads(cli, dependent_checks, "query")
        check_payloads(cli, dependent_checks, "mark", "failed", "--record", str(review_a["record_id"]))
        failed = {**review_a, "status": "failed"}

        assert check_payloads(cli, dependent_checks, "query", "--frontier", "--status", "pending") == [
            audit_a,
            review_b,
        ]
        statuses = ["--status", "pending", "--status", "failed"]
        assert check_payloads(cli, dependent_checks, "query", "--frontier", *statuses) == [failed, review_b]
        assert check_payloads(cli, dependent_checks, "query", "--frontier") == [failed, review_b]

    @pytest.mark.usefixtures("dependent_checks")
    def test_applies_age_before_frontier_and_limit(self, cli: click.Command, aged_results: list[str]) -> None:
        (audit,) = check_payloads(cli, aged_results, "query", "--check", "audit", "--status", "failed")
        check_payloads(cli, aged_results, "mark", "passed", "--check", "review")

        assert check_payloads(cli, aged_results, "query", "--older-than", "1d", "--frontier", "--limit", "1") == [
            audit
        ]

    def test_fractional_duration_matches_only_after_the_threshold(
        self, cli: click.Command, scanned: list[str], mocker: MockerFixture
    ) -> None:
        clock = mocker.patch.object(time, "time_ns", return_value=time.time_ns() + 1000)
        check_payloads(cli, scanned, "mark", "passed", "--check", "audit")
        completed = check_payloads(cli, scanned, "query", "--status", "passed")
        assert len(completed) == 2

        clock.return_value += 90 * 60 * 1_000_000_000
        assert check_payloads(cli, scanned, "query", "--older-than", "1.5h") == []
        clock.return_value += 1000
        assert check_payloads(cli, scanned, "query", "--older-than", "1.5h") == completed

    @pytest.mark.parametrize(
        "filters",
        [["--older-than", "200000000d"], ["--older-than", "1d", "--status", "pending"]],
        ids=["large-age", "pending"],
    )
    def test_age_filters_with_no_matches_succeed(
        self, cli: click.Command, aged_results: list[str], filters: list[str]
    ) -> None:
        assert check_payloads(cli, aged_results, "query", *filters) == []

    def test_group_help_lists_query(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["checks", "--help"])

        assert result.exit_code == 0
        assert "query" in result.stdout.partition("Commands")[2].split()

    @pytest.mark.parametrize(
        ("option", "value"),
        [
            ("--fileset", "@/bad"),
            ("--fileset", "two words"),
            ("--match", "any"),
            ("--check", "2_bad"),
            ("--relation", "2_bad"),
            ("--record", "0"),
            ("--record", "-1"),
            ("--record", "one"),
            ("--older-than-days", "1"),
            ("--older-than", "30"),
            ("--older-than", "-1h"),
            ("--older-than", "1ns"),
            ("--older-than", "one"),
            ("--older-than", "1000000000d"),
            ("--limit", "0"),
            ("--limit", "-1"),
            ("--limit", "1.5"),
            ("--status", ""),
        ],
    )
    def test_rejects_malformed_filters_and_limits(self, cli: click.Command, option: str, value: str) -> None:
        result = CliRunner().invoke(cli, ["-p", "automation", "checks", "query", "--context", "test", option, value])

        assert result.exit_code == 2
        assert not result.stdout
        assert option in result.stderr

    @pytest.mark.parametrize("argument", ["--all", "--unconfigured", "--if-current", "--selector"])
    def test_rejects_unsupported_arguments(self, cli: click.Command, argument: str) -> None:
        result = CliRunner().invoke(cli, ["-p", "automation", "checks", "query", "--context", "test", argument])

        assert result.exit_code == 2
        assert not result.stdout
        assert argument in result.stderr

    def test_reports_stored_endpoints_and_current_descriptions_for_a_reverse_check(
        self, cli: click.Command, tmp_path: Path, scanned: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path / "src")
        (tmp_path / "src/b.py").unlink()
        (tmp_path / "tests/test_b.py").unlink()
        path = tmp_path / "depmesh.toml"
        path.write_text(path.read_text().replace("Check coverage.", "Updated criteria."))
        filters = [
            "--check",
            "audit",
            "-r",
            "tested_by",
            "--relation",
            "tests",
            "--source",
            "absent.py",
            "--source",
            "./b.py",
            "--target",
            "@/tests/other.py",
            "--target",
            "../tests/test_b.py",
            "--status",
            "failed",
            "--status",
            "pending",
            "--limit",
            "1",
        ]

        result = CliRunner().invoke(
            cli, [*scanned, "-p", "automation", "checks", "query", "--context", "test", *filters]
        )

        assert result.exit_code == 0, result.exception
        assert not result.stderr
        (record,) = cell_payloads(json_lines(result.stdout))
        record_id = record["record_id"]
        assert isinstance(record_id, int) and record_id > 0
        assert record == {
            "type": "check_record",
            "record_id": record_id,
            "check": "audit",
            "relation": "tests",
            "source": "@/src/b.py",
            "source_state": "present",
            "target": "@/tests/test_b.py",
            "target_state": "present",
            "check_description": "Updated criteria.",
            "relation_description": "Tests related to the input artifacts.",
            "status": "pending",
            "report": None,
            "content": None,
        }

    def test_narrow_scan_does_not_limit_later_queries_or_reserve_batches(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        runner = CliRunner()
        args = [*scanned, "-p", "automation", "checks"]
        limited = runner.invoke(cli, [*args, "scan", "--context", "test", "--check", "audit"])
        assert limited.exit_code == 0, limited.stdout
        assert json.loads(limited.stdout)["pairs"] == 2

        def query(*filters: str) -> list[dict[str, object]]:
            result = runner.invoke(cli, [*args, "query", "--context", "test", *filters])
            assert result.exit_code == 0, result.stdout
            return cell_payloads(json_lines(result.stdout))

        rows = query()
        assert [(row["check"], row["source"]) for row in rows] == [
            ("audit", "@/src/a.py"),
            ("audit", "@/src/b.py"),
            ("review", "@/src/a.py"),
            ("review", "@/src/b.py"),
        ]
        assert query("--check", "audit", "@/src/b.py") == rows[1:2]
        assert query("--status", "pending", "--fileset", "changes", "--limit", "1") == rows[1:2]
        assert query("--status", "pending", "--limit", "1") == rows[:1]
        assert query("--status", "pending", "--limit", "2") == rows[:2]
        assert query("--check", "review", "--check", "audit", "--limit", "2") == rows[:2]
        assert query("--record", str(rows[3]["record_id"]), "--record", str(rows[0]["record_id"])) == [
            rows[0],
            rows[3],
        ]
        assert query() == rows

    def test_removed_status_preserves_exact_spelling_and_multiline_report(
        self, cli: click.Command, tmp_path: Path, scanned: list[str]
    ) -> None:
        path = tmp_path / "depmesh.toml"
        original = path.read_text()
        status = " needs REVIEW "
        report = "Check the first line.\nSee the second line."
        custom = (
            f'statuses = {{ pending = "No result.", "{status}" = "Needs review." }}\n'
            f'processors.start = {{ kind = "constant", input = ["pending"], output = ["{status}"] }}'
        )
        path.write_text(original.replace(CHECK_STATUSES, custom, 1))
        (first,) = check_payloads(cli, scanned, "query", "--check", "audit", "--limit", "1")
        check_payloads(cli, scanned, "mark", status, "--record", str(first["record_id"]), "--report", report)
        path.write_text(original)
        args = [*scanned, "-p", "automation", "checks", "query", "--context", "test", "--status"]

        result = CliRunner().invoke(cli, [*args, status])
        trimmed = CliRunner().invoke(cli, [*args, status.strip()])

        assert result.exit_code == trimmed.exit_code == 0
        (row,) = cell_payloads(json_lines(result.stdout))
        assert (row["record_id"], row["status"], row["report"]) == (first["record_id"], status, report)
        assert not trimmed.stdout

    @pytest.mark.parametrize("protocol", ["human", "llm"])
    def test_text_identifies_the_selected_record(self, cli: click.Command, scanned: list[str], protocol: str) -> None:
        result = CliRunner().invoke(
            cli, [*scanned, "-p", protocol, "checks", "query", "--context", "test", "--check", "audit", "@/src/b.py"]
        )

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        for field in ("audit", "@/src/b.py", "@/tests/test_b.py", "pending", "Check coverage."):
            assert field in result.stdout
        assert "@/src/a.py" not in result.stdout
        if protocol == "llm":
            assert "type=check_records" in result.stdout.splitlines()

    @pytest.mark.parametrize("protocol", ["human", "llm"])
    def test_text_shares_descriptions_across_one_ordered_listing(
        self, cli: click.Command, scanned: list[str], protocol: str
    ) -> None:
        result = CliRunner().invoke(
            cli, [*scanned, "-p", protocol, "checks", "query", "--context", "test", "--limit", "3"]
        )

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        lines = result.stdout.splitlines()
        if protocol == "llm":
            assert result.stdout.count(" BEGIN--\n") == 1
            assert lines.count("kind=check_records") == lines.count("type=check_records") == 1
        assert result.stdout.count("Check coverage.") == 1
        assert result.stdout.count("Tests related to the input artifacts.") == 1
        assert "Artifacts tested by the input artifacts." not in result.stdout
        rows = [line.split() for line in lines if re.match(r"\s*\d+\s", line)]
        assert [row[1:] for row in rows] == [
            ["pending", "audit", "@/src/a.py", "@/tests/test_a.py"],
            ["pending", "audit", "@/src/b.py", "@/tests/test_b.py"],
            ["pending", "review", "@/src/a.py", "@/tests/test_a.py"],
        ]

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    @pytest.mark.usefixtures("scanned")
    def test_empty_cache_emits_no_records(self, cli: click.Command, tmp_path: Path, protocol: str) -> None:
        options = ["--config", str(tmp_path / "depmesh.toml"), "--cache-dir", str(tmp_path / "other")]
        result = CliRunner().invoke(cli, [*options, "-p", protocol, "checks", "query", "--context", "test"])

        assert result.exit_code == 0, result.exception
        assert not result.stdout
        assert not result.stderr

    @pytest.mark.parametrize(
        ("options", "invalid"),
        [
            (["--source"], "@/src/../../outside.py"),
            (["--target"], "@/src/../../outside.py"),
            (["--match", "source"], "@/src/../../outside.py"),
            (["--match", "source", "--directory"], "@/../"),
        ],
    )
    def test_invalid_path_preserves_original_spelling(
        self, cli: click.Command, scanned: list[str], options: list[str], invalid: str
    ) -> None:
        result = CliRunner().invoke(
            cli, [*scanned, "-p", "automation", "checks", "query", "--context", "test", *options, invalid]
        )

        assert result.exit_code == 1
        assert not result.stderr
        assert_error_cells(
            json_lines(result.stdout),
            [cli_errors.InvalidArguments(reason=InvalidProjectPath(path=invalid).format_message())],
        )

    @pytest.mark.parametrize(
        ("arguments", "indices"),
        [
            (["@/tests/test_b.py"], [3]),
            (["--fileset", "tests"], [2, 3]),
            (["--directory", "@/tests"], [2, 3]),
            (["--files-from", "-"], [3]),
        ],
    )
    def test_direct_filters_use_each_checks_policy_when_match_is_omitted(
        self, cli: click.Command, scanned: list[str], arguments: list[str], indices: list[int]
    ) -> None:
        rows = check_payloads(cli, scanned, "query")

        selected = check_payloads(cli, scanned, "query", *arguments, stdin=b"tests/test_b.py\n")

        assert selected == [rows[i] for i in indices]


class TestReportValue:
    def test_omission_preserves_the_existing_report(self) -> None:
        assert _report_value(None).unwrap() is None

    @pytest.mark.parametrize("text", ["", " Last \n"])
    def test_last_text_option_wins(self, text: str) -> None:
        assert _report_value(["-", text]).unwrap() == text

    def test_hyphen_reads_stdin(self, mocker: MockerFixture) -> None:
        with TextIOWrapper(BytesIO(b"stdin\r\n")) as stream:
            mocker.patch.object(sys, "stdin", stream)
            assert _report_value(["text", "-"]).unwrap() == "stdin\r\n"

    def test_propagates_read_failure(self, mocker: MockerFixture) -> None:
        mocker.patch.object(sys, "stdin", None)

        assert _report_value(["-"]).is_err(ReportReadFailed)


class TestReadReport:
    @pytest.mark.parametrize("text", ["", " résumé\r\nline two\n"])
    def test_reads_utf8_without_newline_translation_or_trimming(self, text: str, mocker: MockerFixture) -> None:
        with TextIOWrapper(BytesIO(text.encode()), encoding="ascii") as stream:
            mocker.patch.object(sys, "stdin", stream)
            assert _read_report().unwrap() == text

    def test_rejects_malformed_utf8(self, mocker: MockerFixture) -> None:
        with TextIOWrapper(BytesIO(b"first line\n\xff")) as stream:
            mocker.patch.object(sys, "stdin", stream)
            assert _read_report().is_err(ReportReadFailed)

    def test_unavailable_stdin_reports_a_read_failure(self, mocker: MockerFixture) -> None:
        mocker.patch.object(sys, "stdin", None)

        assert _read_report().is_err(ReportReadFailed)

    def test_closed_stdin_reports_a_read_failure(self, mocker: MockerFixture) -> None:
        with TextIOWrapper(BytesIO()) as stream:
            stream.close()
            mocker.patch.object(sys, "stdin", stream)
            assert _read_report().is_err(ReportReadFailed)

    def test_reports_read_failures(self, mocker: MockerFixture) -> None:
        stream = mocker.patch.object(sys, "stdin")
        stream.buffer.read.side_effect = PermissionError("access denied")

        (error,) = _read_report().unwrap_err()

        assert isinstance(error, ReportReadFailed)
        assert "access denied" in error.reason
        assert isinstance(error.cause, PermissionError)


class TestMarkChecks:
    def test_result_awaiting_review_survives_rescan_until_manual_requeue(
        self, cli: click.Command, tmp_path: Path, scanned: list[str], mocker: MockerFixture
    ) -> None:
        path = tmp_path / "depmesh.toml"
        custom = """statuses = { pending = "No result.", suspected = "Review needed.", passed = "OK." }
processors.start = { kind = "constant", input = ["pending"], output = ["suspected"] }
processors.review = { kind = "command", command = ["./unused"], input = ["suspected"], output = ["passed"] }"""
        path.write_text(path.read_text().replace(CHECK_STATUSES, custom, 1))
        (original,) = check_payloads(cli, scanned, "query", "--check", "audit", "@/src/b.py")
        record = ["--record", str(original["record_id"])]
        check_payloads(cli, scanned, "mark", "suspected", *record, "--report", "Check the example.")
        expected = {**original, "status": "suspected", "report": "Check the example."}
        advance_two_days(mocker)

        (scan,) = check_payloads(cli, scanned, "scan", "--check", "audit")

        assert scan["records_created"] == 0
        assert scan["statuses"] == {"pending": 1, "suspected": 1}
        assert check_payloads(cli, scanned, "query", "--status", "pending", *record) == []
        assert check_payloads(cli, scanned, "query", "--older-than", "1d", *record) == [expected]
        assert check_payloads(cli, scanned, "query", "--frontier", *record) == [expected]
        (marked,) = check_payloads(cli, scanned, "mark", "pending", *record)
        assert marked["records_changed"] == 1
        assert check_payloads(cli, scanned, "query", *record) == [original]

    def test_if_current_updates_only_matching_pending_ids_in_the_selected_context(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        current, obsolete = check_payloads(cli, scanned, "query", "--check", "audit")
        check_payloads(cli, scanned, "scan", "--check", "audit", context="other")
        foreign_rows = check_payloads(cli, scanned, "query", context="other")
        _, foreign = foreign_rows
        (tmp_path / "src/b.py").write_text("changed")
        check_payloads(cli, scanned, "scan")
        (tmp_path / "src/a.py").write_text("not yet scanned")
        ids = [part for row in (current, obsolete, foreign) for part in ("--record", str(row["record_id"]))]
        filters = ["--if-current", "--status", "pending", *ids]

        assert check_payloads(cli, scanned, "query", "--status", "pending", *ids) == [current]
        for report, expected in [("details", 1), ("retry", 0)]:
            marked = check_payloads(cli, scanned, "mark", "failed", *filters, "--report", report)
            assert marked == [{"type": "check_mark", "records_changed": expected, "content": None}]

        assert check_payloads(cli, scanned, "query", "--status", "failed") == [
            {**current, "status": "failed", "report": "details"}
        ]
        assert check_payloads(cli, scanned, "query", "--outdated", *ids) == [obsolete]
        assert check_payloads(cli, scanned, "query", context="other") == foreign_rows

    @pytest.mark.parametrize("obsolete", [False, True])
    def test_foreign_record_rejects_the_entire_request(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, obsolete: bool
    ) -> None:
        check_payloads(cli, scanned, "scan", "--check", "audit", context="other")
        foreign_rows = check_payloads(cli, scanned, "query", context="other")
        _, foreign = foreign_rows
        scope = ["--outdated"] if obsolete else []
        if obsolete:
            (tmp_path / "src/b.py").write_text("changed")
            check_payloads(cli, scanned, "scan", "--check", "audit", context="other")
        expected = [foreign] if obsolete else foreign_rows
        assert check_payloads(cli, scanned, "query", *scope, context="other") == expected
        before = check_payloads(cli, scanned, "query")
        ids = ["--record", str(before[0]["record_id"]), "--record", str(foreign["record_id"])]

        args = [*scanned, "-p", "automation", "checks", "mark", "passed", "--context", "test", *ids]
        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 1
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["code"], error["record_id"]) == ("record_not_current", foreign["record_id"])
        assert check_payloads(cli, scanned, "query") == before
        assert check_payloads(cli, scanned, "query", *scope, context="other") == expected

    def test_late_result_stays_with_its_file_version_until_a_revert(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, mocker: MockerFixture
    ) -> None:
        selection = ["--check", "audit", "@/src/b.py"]
        (original,) = check_payloads(cli, scanned, "query", *selection)
        record = ["--record", str(original["record_id"])]
        source = tmp_path / "src/b.py"
        source.write_text("changed")
        check_payloads(cli, scanned, "scan", "--check", "audit")
        (replacement,) = check_payloads(cli, scanned, "query", *selection)
        assert replacement["record_id"] != original["record_id"]
        assert replacement["status"] == "pending"
        assert check_payloads(cli, scanned, "query", "--outdated", *record) == [original]
        assert check_payloads(cli, scanned, "query", "--frontier", *selection) == [replacement]
        (summary,) = check_payloads(cli, scanned, "summary", *selection)
        assert summary["statuses"] == {"pending": 1}

        advance_two_days(mocker)
        assert check_payloads(cli, scanned, "query", "--outdated", "--older-than", "1d") == []
        mark = ["mark", "failed", *record, "--status", "pending", "--report", "details"]
        (marked,) = check_payloads(cli, scanned, *mark)

        assert marked["records_changed"] == 1
        retry = CliRunner().invoke(cli, [*scanned, "-p", "automation", "checks", *mark, "--context", "test"])
        assert retry.exit_code == 1
        (error,) = cell_payloads(json_lines(retry.stdout))
        assert (error["code"], error["record_id"]) == ("record_not_current", original["record_id"])
        assert f"depmesh checks query --context CONTEXT --record {original['record_id']}" in str(error["content"])
        assert f"depmesh checks query --context CONTEXT --outdated --record {original['record_id']}" in str(
            error["content"]
        )
        expected = {**original, "status": "failed", "report": "details"}
        assert check_payloads(cli, scanned, "query", "--outdated", *record) == [expected]
        assert check_payloads(cli, scanned, "query", *selection) == [replacement]
        (pending,) = check_payloads(cli, scanned, "query", "--outdated", "--status", "pending")
        assert pending["check"] == "review"

        source.write_text("")
        (scan,) = check_payloads(cli, scanned, "scan", "--check", "audit")
        assert scan["records_created"] == 0
        assert scan["records_removed"] == 2
        assert check_payloads(cli, scanned, "query", *selection) == [expected]
        assert check_payloads(cli, scanned, "query", "--outdated") == []

    def test_updates_all_matches_including_records_that_are_blocked(
        self, cli: click.Command, dependent_checks: list[str]
    ) -> None:
        before = check_payloads(cli, dependent_checks, "query")

        assert check_payloads(cli, dependent_checks, "mark", "passed", "--all") == [
            {"type": "check_mark", "records_changed": 4, "content": None}
        ]
        assert check_payloads(cli, dependent_checks, "query") == [{**row, "status": "passed"} for row in before]

    def test_group_help_lists_mark(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["checks", "--help"])

        assert result.exit_code == 0
        assert "mark" in result.stdout.partition("Commands")[2].split()

    @pytest.mark.parametrize(
        "arguments",
        [
            ["--all"],
            ["", "--all"],
            ["passed", "--record", "0"],
            ["passed", "--older-than", "0s"],
            ["passed", "--status", ""],
            ["passed", "--all", "--limit", "1"],
            ["passed", "--all", "--frontier"],
            ["passed", "--all", "--fields", "check"],
            ["passed", "--all", "--order-by", "target"],
            ["passed", "--all", "--outdated"],
            ["passed", "--match", "any"],
        ],
    )
    def test_rejects_malformed_arguments_and_query_only_options(
        self, cli: click.Command, arguments: list[str]
    ) -> None:
        result = CliRunner().invoke(cli, ["-p", "automation", "checks", "mark", "--context", "test", *arguments])

        assert result.exit_code == 2
        assert not result.stdout
        assert result.stderr

    @pytest.mark.parametrize(
        "arguments",
        [
            ["passed"],
            ["failed", "--report", "details"],
            ["passed", "--if-current", "--all", "--report", "-"],
            ["passed", "--if-current", "--files-from", "-", "--match", "source"],
            ["passed", "--match", "target"],
            ["passed", "--all", "extra"],
            ["passed", "--all", "extra", "--match", "source"],
            ["passed", "--all", "--match", "target"],
            ["passed", "--files-from", "-", "--match", "either", "--report", "-"],
            ["passed", "--report", "-", "--report", "text", "--files-from", "-", "--match", "either"],
            ["passed", "--files-from", "-", "--fileset", "changes"],
            ["pending", "--all", "--report", ""],
            ["pending", "--all", "--report", "-"],
        ],
    )
    def test_rejects_invalid_requests_before_reading_stdin_or_writing_records(
        self, cli: click.Command, scanned: list[str], arguments: list[str]
    ) -> None:
        before = check_payloads(cli, scanned, "query")
        result = CliRunner().invoke(
            cli, [*scanned, "-p", "automation", "checks", "mark", "--context", "test", *arguments], input=b"\xff"
        )

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = json_lines(result.stdout)
        assert (error["type"], error["code"]) == ("error", "invalid_arguments")
        assert check_payloads(cli, scanned, "query") == before

    def test_if_current_requires_ids_before_running_a_fileset_command(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text(path.read_text().replace("print('src/b.py')", "from pathlib import Path; Path('ran').touch()"))
        args = [*scanned, "-p", "automation", "checks", "mark", "passed", "--context", "test", "--if-current"]

        result = CliRunner().invoke(cli, [*args, "--fileset", "changes", "--match", "source"])

        assert result.exit_code == 1
        assert not (tmp_path / "ran").exists()
        assert_error_cells(
            json_lines(result.stdout),
            [cli_errors.InvalidArguments(reason="--if-current requires at least one --record ID.")],
        )

    @staticmethod
    @pytest.mark.parametrize(
        ("filters", "indices"),
        [
            (["--all"], [0, 1, 2, 3]),
            (["--all", "--check", "review"], [2, 3]),
            (["--status", "failed"], []),
            (["../tests/test_b.py"], [3]),
            (["--fileset", "changes"], [1, 3]),
            (["a.py", "../tests/test_a.py", "--match", "both"], [0, 2]),
            (["--fileset", "changes", "--match", "source"], [1, 3]),
            (["--directory", ".", "--match", "source", "--check", "review"], [2, 3]),
            (["--check", "audit"], [0, 1]),
            (["--relation", "links"], []),
            (["-r", "tested_by", "--relation", "links"], [0, 1, 2, 3]),
            (["--source", "a.py"], [0, 2]),
            (["--target", "../tests/test_b.py"], [1, 3]),
            (["--check", "review", "--source", "@/src/b.py", "--status", "failed", "--status", "pending"], [3]),
        ],
    )
    def test_updates_only_matching_records(
        cli: click.Command,
        scanned: list[str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        filters: list[str],
        indices: list[int],
    ) -> None:
        monkeypatch.chdir(tmp_path / "src")
        rows = check_payloads(cli, scanned, "query")

        marked = check_payloads(cli, scanned, "mark", "passed", *filters)

        assert marked == [{"type": "check_mark", "records_changed": len(indices), "content": None}]
        assert check_payloads(cli, scanned, "query", "--status", "passed") == [
            {**rows[i], "status": "passed"} for i in indices
        ]
        assert check_payloads(cli, scanned, "query", "--status", "pending") == [
            row for i, row in enumerate(rows) if i not in indices
        ]

    @pytest.mark.parametrize(("protocol", "separator"), [("human", ": "), ("llm", "=")])
    def test_shows_changed_record_count_including_zero(
        self, cli: click.Command, scanned: list[str], protocol: str, separator: str
    ) -> None:
        for expected in [2, 0]:
            result = CliRunner().invoke(
                cli, [*scanned, "-p", protocol, "checks", "mark", "--context", "test", "passed", "--check", "audit"]
            )
            assert result.exit_code == 0, result.stdout
            assert not result.stderr
            assert f"records_changed{separator}{expected}" in result.stdout.splitlines()
            if protocol == "llm":
                assert result.stdout.count(" BEGIN--\n") == 1
                assert "type=check_mark" in result.stdout.splitlines()

    @pytest.mark.parametrize("report", ["", " café\r\nline two\n"])
    def test_applies_one_stdin_report_to_every_selected_record(
        self, cli: click.Command, scanned: list[str], report: str
    ) -> None:
        marked = check_payloads(
            cli, scanned, "mark", "failed", "--check", "audit", "--report", "-", stdin=report.encode()
        )

        assert marked == [{"type": "check_mark", "records_changed": 2, "content": None}]
        rows = check_payloads(cli, scanned, "query", "--status", "failed")
        assert [row["report"] for row in rows] == [report, report]

    @pytest.mark.parametrize("reports", [["--report", "details"], ["--report", "first", "--report", "details"]])
    def test_stdin_selection_uses_the_last_literal_report(
        self, cli: click.Command, scanned: list[str], reports: list[str]
    ) -> None:
        rows = check_payloads(cli, scanned, "query")
        filters = ["--files-from", "-", "--match", "target", *reports]

        (marked,) = check_payloads(cli, scanned, "mark", "failed", *filters, stdin=b"tests/test_a.py\n")

        assert marked["records_changed"] == 2
        assert check_payloads(cli, scanned, "query", "--status", "failed") == [
            {**rows[i], "status": "failed", "report": "details"} for i in (0, 2)
        ]
        assert check_payloads(cli, scanned, "query", "--status", "pending") == [rows[1], rows[3]]

    def test_invalid_stdin_preserves_records_and_suppresses_summary(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        before = check_payloads(cli, scanned, "query")
        args = [
            *scanned,
            "-p",
            "automation",
            "checks",
            "mark",
            "--context",
            "test",
            "failed",
            "--all",
            "--report",
            "-",
        ]

        result = CliRunner().invoke(cli, args, input=b"\xff")

        assert result.exit_code == 3
        assert not result.stderr
        (error,) = json_lines(result.stdout)
        assert error["code"] == ReportReadFailed(reason="").code
        assert check_payloads(cli, scanned, "query") == before

    @pytest.mark.parametrize("selection", [[], ["--files-from", "-", "--match", "either"]])
    def test_unavailable_record_rejects_the_entire_request(
        self, cli: click.Command, scanned: list[str], selection: list[str]
    ) -> None:
        before = check_payloads(cli, scanned, "query")
        filters = [*selection, "--record", str(before[0]["record_id"]), "--record", "999"]
        result = CliRunner().invoke(
            cli, [*scanned, "-p", "automation", "checks", "mark", "--context", "test", "passed", *filters]
        )

        assert result.exit_code == 1
        assert not result.stderr
        expected = RecordNotCurrent(record_id=RecordId(999))
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"], error["record_id"]) == ("error", expected.code, 999)
        assert expected.format_message() in str(error["content"])
        assert check_payloads(cli, scanned, "query") == before

    def test_disallowed_status_reports_check_and_exact_status(self, cli: click.Command, scanned: list[str]) -> None:
        before = check_payloads(cli, scanned, "query")
        args = [*scanned, "-p", "automation", "checks", "mark", "--context", "test", " Passed ", "--check", "audit"]

        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 1
        assert not result.stderr
        expected = StatusNotAllowed(check=CheckName("audit"), status=CheckStatus(" Passed "))
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", expected.code)
        assert (error["check"], error["status"]) == ("audit", " Passed ")
        assert expected.format_message() in str(error["content"])
        assert check_payloads(cli, scanned, "query") == before

    def test_repeated_record_ids_change_once_and_requeue_after_survivors(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        rows = check_payloads(cli, scanned, "query")
        ids = ["--record", str(rows[1]["record_id"]), "--record", str(rows[0]["record_id"])]
        filters = [*ids, "--record", str(rows[0]["record_id"]), "--status", "pending"]

        for expected in [2, 0]:
            marked = check_payloads(cli, scanned, "mark", "failed", *filters, "--report", "details")
            assert marked == [{"type": "check_mark", "records_changed": expected, "content": None}]
        assert check_payloads(cli, scanned, "query", "--status", "pending", "--limit", "1") == rows[2:3]
        check_payloads(cli, scanned, "mark", "pending", "--status", "failed")
        assert check_payloads(cli, scanned, "query") == [*rows[2:], *rows[:2]]

    def test_age_alone_requeues_old_results_after_pending_work(
        self, cli: click.Command, aged_results: list[str]
    ) -> None:
        check_payloads(cli, aged_results, "mark", "passed", "--check", "audit", "--status", "failed")
        recent, old, *pending = check_payloads(cli, aged_results, "query")

        (marked,) = check_payloads(cli, aged_results, "mark", "pending", "--older-than", "12h")

        assert marked["records_changed"] == 1
        assert check_payloads(cli, aged_results, "query") == [
            recent,
            *pending,
            {**old, "status": "pending", "report": None},
        ]

    def test_rescan_reuses_the_original_result_and_report_after_a_revert(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, mocker: MockerFixture
    ) -> None:
        (row,) = check_payloads(cli, scanned, "query", "--check", "audit", "@/src/b.py")
        record = ["--record", str(row["record_id"])]
        check_payloads(cli, scanned, "mark", "failed", *record, "--report", "Review the implementation.")
        expected = {**row, "status": "failed", "report": "Review the implementation."}
        assert check_payloads(cli, scanned, "query", *record) == [expected]

        advance_two_days(mocker)
        source = tmp_path / "src/b.py"
        source.write_text("changed")
        check_payloads(cli, scanned, "scan", "--check", "audit")
        assert check_payloads(cli, scanned, "query", *record) == []
        (replacement,) = check_payloads(cli, scanned, "query", "--check", "audit", "@/src/b.py")
        assert replacement["record_id"] != row["record_id"]
        assert replacement["status"] == "pending"
        assert replacement["report"] is None

        source.write_text("")
        check_payloads(cli, scanned, "scan", "--check", "audit")
        assert check_payloads(cli, scanned, "query", "--check", "audit", "@/src/b.py") == [expected]
        assert check_payloads(cli, scanned, "query", "--check", "audit", "@/src/b.py", "--older-than", "1d") == [
            expected
        ]


class TestDeleteChecks:
    @pytest.mark.parametrize("unconfigured", [False, True])
    def test_deletes_only_in_the_requested_context(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, unconfigured: bool
    ) -> None:
        check_payloads(cli, scanned, "scan", context="other")
        original = check_payloads(cli, scanned, "query")
        survivors = check_payloads(cli, scanned, "query", "--check", "audit", context="other")
        path = tmp_path / "depmesh.toml"
        configuration = path.read_text()
        if unconfigured:
            path.write_text(configuration.partition("[checks.review]")[0])
        filters = ["--unconfigured"] if unconfigured else ["--check", "review"]

        (deleted,) = check_payloads(cli, scanned, "delete", *filters, context="other")

        assert deleted["records_removed"] == 2
        path.write_text(configuration)
        assert check_payloads(cli, scanned, "query") == original
        assert check_payloads(cli, scanned, "query", context="other") == survivors

    def test_deletes_only_outdated_pending_versions(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        check_payloads(cli, scanned, "mark", "passed", "--check", "audit", "@/src/b.py")
        completed, pending = check_payloads(cli, scanned, "query", "--source", "@/src/b.py")
        (tmp_path / "src/b.py").write_text("changed")
        check_payloads(cli, scanned, "scan")
        current = check_payloads(cli, scanned, "query")
        filters = ["--outdated", "--status", "pending"]

        assert check_payloads(cli, scanned, "query", *filters) == [pending]
        (deleted,) = check_payloads(cli, scanned, "delete", *filters)

        assert deleted["records_removed"] == 1
        assert check_payloads(cli, scanned, "query", "--outdated") == [completed]
        assert check_payloads(cli, scanned, "query") == current

    def test_group_help_lists_delete(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["checks", "--help"])

        assert result.exit_code == 0
        assert "delete" in result.stdout.partition("Commands")[2].split()

    @pytest.mark.parametrize(
        "arguments",
        [
            ["--fileset", "@/bad"],
            ["--limit", "1"],
            ["--frontier"],
            ["--if-current"],
            ["--fields", "check"],
            ["--order-by", "target"],
            ["--report", "details"],
            ["--record", "0"],
            ["--older-than", "0s"],
            ["--status", ""],
            ["--check", "2_bad"],
            ["--relation", "2_bad"],
        ],
    )
    def test_rejects_malformed_filters_and_unsupported_arguments(
        self, cli: click.Command, arguments: list[str]
    ) -> None:
        result = CliRunner().invoke(cli, ["-p", "automation", "checks", "delete", "--context", "test", *arguments])

        assert result.exit_code == 2
        assert not result.stdout
        assert arguments[0] in result.stderr

    @pytest.mark.parametrize(
        "arguments",
        [
            [],
            ["--match", "either"],
            ["--all", "--fileset", "changes"],
            ["--directory", "", "--match", "either"],
            ["--all", "--fileset", "changes", "--match", "source"],
            ["--directory", "@/src", "--directory", "@/", "--match", "both"],
            ["--fileset", "changes", "--fileset", "changes", "--match", "source"],
            ["--files-from", "-", "--files-from", "-", "--match", "source"],
            ["@/src/a.py", "--match", "target", "--match", "either"],
            ["--all", "--match", "either"],
            ["--unconfigured", "@/src/a.py", "--match", "source"],
            ["--unconfigured", "--directory", "@/src", "--match", "source"],
            ["--unconfigured", "--fileset", "changes", "--match", "source"],
            ["--unconfigured", "--files-from", "-", "--match", "source"],
            ["--unconfigured", "--all"],
            ["--unconfigured", "--outdated"],
            ["--unconfigured", "--match", "source"],
            ["--unconfigured", "--check", "audit"],
            ["--unconfigured", "-r", "tests"],
            ["--unconfigured", "--record", "1"],
            ["--unconfigured", "--source", "@/src/a.py"],
            ["--unconfigured", "--target", "@/tests/test_a.py"],
            ["--unconfigured", "--status", "pending"],
            ["--unconfigured", "--older-than", "1d"],
        ],
    )
    def test_rejects_unsafe_combinations_before_deletion(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, arguments: list[str]
    ) -> None:
        before = check_payloads(cli, scanned, "query")
        path = tmp_path / "depmesh.toml"
        original = path.read_text()
        path.write_text(original.partition("[checks.review]")[0])

        result = CliRunner().invoke(
            cli, [*scanned, "-p", "automation", "checks", "delete", "--context", "test", *arguments]
        )

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "invalid_arguments")
        path.write_text(original)
        assert check_payloads(cli, scanned, "query") == before

    @staticmethod
    @pytest.mark.parametrize(
        ("filters", "indices"),
        [
            (["--all"], [0, 1, 2, 3]),
            (["--all", "--check", "review"], [2, 3]),
            (["--status", "failed"], []),
            (["../tests/test_b.py"], [3]),
            (["--fileset", "changes"], [1, 3]),
            (["a.py", "--match", "source"], [0, 2]),
            (["--fileset", "changes", "--match", "target"], []),
            (["--directory", "../tests/", "--match", "target", "--source", "b.py"], [1, 3]),
            (["--files-from", "-", "--match", "either"], []),
            (["--relation", "links"], []),
            (["-r", "tested_by", "--relation", "links"], [0, 1, 2, 3]),
            (["--source", "a.py"], [0, 2]),
            (["--target", "../tests/test_b.py"], [1, 3]),
            (["--check", "audit", "--source", "@/src/b.py", "--status", "failed", "--status", "pending"], [1]),
        ],
    )
    def test_deletes_only_current_matches_and_preserves_surviving_queue_order(
        cli: click.Command,
        scanned: list[str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        filters: list[str],
        indices: list[int],
    ) -> None:
        monkeypatch.chdir(tmp_path / "src")
        rows = check_payloads(cli, scanned, "query")

        deleted = check_payloads(cli, scanned, "delete", *filters)

        assert deleted == [{"type": "check_delete", "records_removed": len(indices), "content": None}]
        assert check_payloads(cli, scanned, "query") == [row for i, row in enumerate(rows) if i not in indices]

    @pytest.mark.parametrize(
        ("invalid", "expected"),
        [(b"\xff", InvalidPathEncoding(line=2)), (b"../outside", InvalidSelectedPath(line=2, path="../outside"))],
    )
    def test_malformed_stdin_rejects_all_paths_before_deletion(
        self,
        cli: click.Command,
        scanned: list[str],
        invalid: bytes,
        expected: InvalidPathEncoding | InvalidSelectedPath,
    ) -> None:
        before = check_payloads(cli, scanned, "query")
        args = [
            *scanned,
            "-p",
            "automation",
            "checks",
            "delete",
            "--context",
            "test",
            "--files-from",
            "-",
            "--match",
            "source",
        ]

        result = CliRunner().invoke(cli, args, input=b"src/a.py\n" + invalid)

        assert result.exit_code == 3
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"], error["line"]) == ("error", expected.code, 2)
        assert "--files-from -" in str(error["content"])
        assert expected.format_message() in str(error["content"])
        assert check_payloads(cli, scanned, "query") == before

    @pytest.mark.parametrize("scope", [[], ["--outdated"]], ids=["current", "obsolete"])
    def test_age_deletes_only_previewed_visible_results(
        self, cli: click.Command, aged_results: list[str], tmp_path: Path, scope: list[str]
    ) -> None:
        check_payloads(cli, aged_results, "mark", "failed", "--source", "@/src/b.py")
        if scope:
            for name in ("a.py", "b.py"):
                (tmp_path / "src" / name).write_text("changed")
            check_payloads(cli, aged_results, "scan")
        audit, *survivors = check_payloads(cli, aged_results, "query", *scope)
        path = tmp_path / "depmesh.toml"
        original = path.read_text()
        path.write_text(original.partition("[checks.review]")[0])
        filters = [*scope, "--older-than", "1d"]

        assert check_payloads(cli, aged_results, "query", *filters) == [audit]
        (deleted,) = check_payloads(cli, aged_results, "delete", *filters)

        assert deleted["records_removed"] == 1
        path.write_text(original)
        assert check_payloads(cli, aged_results, "query", *scope) == survivors

    @pytest.mark.parametrize(
        "selection",
        [["@/src/b.py", "--check", "audit"], ["--directory", "@/src", "--match", "source", "--check", "audit"]],
    )
    def test_deleting_one_previewed_result_prevents_reuse_only_for_that_check_on_revert(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, selection: list[str]
    ) -> None:
        source = tmp_path / "src/b.py"
        check_payloads(cli, scanned, "mark", "failed", "--source", "@/src/b.py", "--report", "details")
        audit, review = check_payloads(cli, scanned, "query", "--status", "failed")
        source.write_text("changed")
        check_payloads(cli, scanned, "scan")
        current = check_payloads(cli, scanned, "query")
        filters = ["--outdated", *selection, "--status", "failed", "-r", "tested_by"]

        assert check_payloads(cli, scanned, "query", "--outdated") == [audit, review]
        assert check_payloads(cli, scanned, "query", *filters) == [audit]
        assert check_payloads(cli, scanned, "delete", *filters) == [
            {"type": "check_delete", "records_removed": 1, "content": None}
        ]
        assert check_payloads(cli, scanned, "query", "--outdated") == [review]
        assert check_payloads(cli, scanned, "query") == current

        source.write_text("")
        check_payloads(cli, scanned, "scan")
        restored, fresh = check_payloads(cli, scanned, "query", "--source", "@/src/b.py")
        assert restored == review
        assert fresh["record_id"] != audit["record_id"]
        assert fresh == {**audit, "record_id": fresh["record_id"], "status": "pending", "report": None}

    @pytest.mark.parametrize("flags", [["--all"], ["--outdated"], ["--outdated", "--all"]])
    def test_explicit_scope_removes_only_the_selected_versions(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, flags: list[str]
    ) -> None:
        check_payloads(cli, scanned, "mark", "passed", "--source", "@/src/a.py", "--report", "assessed")
        (tmp_path / "src/a.py").write_text("changed")
        check_payloads(cli, scanned, "scan")
        current = check_payloads(cli, scanned, "query")
        obsolete = check_payloads(cli, scanned, "query", "--outdated")
        outdated = "--outdated" in flags

        assert check_payloads(cli, scanned, "delete", *flags) == [
            {"type": "check_delete", "records_removed": 2 if outdated else 4, "content": None}
        ]
        assert check_payloads(cli, scanned, "query") == (current if outdated else [])
        assert check_payloads(cli, scanned, "query", "--outdated") == ([] if outdated else obsolete)

    def test_record_ids_select_matches_once_and_ignore_unavailable_ids(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        first, *others = check_payloads(cli, scanned, "query")
        ids = ["--record", str(first["record_id"])] * 2 + ["--record", "999"]

        for expected in [1, 0]:
            assert check_payloads(cli, scanned, "delete", *ids) == [
                {"type": "check_delete", "records_removed": expected, "content": None}
            ]
            assert check_payloads(cli, scanned, "query") == others

    def test_unconfigured_removes_all_hidden_versions_without_affecting_configured_checks(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        check_payloads(cli, scanned, "mark", "failed", "--all", "--report", "details")
        (tmp_path / "src/a.py").write_text("changed")
        check_payloads(cli, scanned, "scan")
        path = tmp_path / "depmesh.toml"
        original = path.read_text()
        path.write_text(original.partition("[checks.review]")[0])
        current = check_payloads(cli, scanned, "query")
        obsolete = check_payloads(cli, scanned, "query", "--outdated")
        assert len(current) == 2 and len(obsolete) == 1

        for expected in [3, 0]:
            assert check_payloads(cli, scanned, "delete", "--unconfigured") == [
                {"type": "check_delete", "records_removed": expected, "content": None}
            ]

        path.write_text(original)
        assert check_payloads(cli, scanned, "query") == current
        assert check_payloads(cli, scanned, "query", "--outdated") == obsolete

    @pytest.mark.parametrize(("protocol", "separator"), [("human", ": "), ("llm", "=")])
    def test_shows_removed_count_even_after_retry(
        self, cli: click.Command, scanned: list[str], protocol: str, separator: str
    ) -> None:
        for expected in [2, 0]:
            result = CliRunner().invoke(
                cli, [*scanned, "-p", protocol, "checks", "delete", "--context", "test", "--check", "audit"]
            )
            assert result.exit_code == 0, result.stdout
            assert not result.stderr
            assert f"records_removed{separator}{expected}" in result.stdout.splitlines()
            if protocol == "llm":
                assert result.stdout.count(" BEGIN--\n") == 1
                assert "type=check_delete" in result.stdout.splitlines()
        assert check_payloads(cli, scanned, "query", "--check", "audit") == []


class TestProjectCommandContext:
    @pytest.mark.parametrize("arguments", [["list"], ["delete", "test"]])
    def test_requires_a_project_before_accessing_storage(
        self, cli: click.Command, tmp_path: Path, arguments: list[str]
    ) -> None:
        cache = tmp_path / "cache"
        options = ["--config", str(tmp_path / "missing.toml"), "--cache-dir", str(cache), "-p", "automation"]

        result = CliRunner().invoke(cli, [*options, "context", *arguments])

        assert result.exit_code == 2
        (error,) = cell_payloads(json_lines(result.stdout))
        assert error["code"] == "config_not_found"
        assert not cache.exists()


class TestListContexts:
    def test_counts_all_versions_without_loading_configuration(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        check_payloads(cli, scanned, "mark", "failed", "--check", "audit", "--report", "details")
        (tmp_path / "src/a.py").write_text("changed")
        check_payloads(cli, scanned, "scan")
        check_payloads(cli, scanned, "scan", "--check", "audit", context=" Test ")
        (tmp_path / "depmesh.toml").write_bytes(b"\xff")
        monkeypatch.chdir(tmp_path / "src")

        options = ["--cache-dir", str(tmp_path / "cache"), "-p", "automation"]
        result = CliRunner().invoke(cli, [*options, "context", "list"])

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        assert cell_payloads(json_lines(result.stdout)) == [
            {"type": "context", "context": " Test ", "records": 2, "content": None},
            {"type": "context", "context": "test", "records": 6, "content": None},
        ]

    @pytest.mark.usefixtures("scanned")
    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_empty_cache_emits_nothing(self, cli: click.Command, tmp_path: Path, protocol: str) -> None:
        options = ["--config", str(tmp_path / "depmesh.toml"), "--cache-dir", str(tmp_path / "other")]
        result = CliRunner().invoke(cli, [*options, "-p", protocol, "context", "list"])

        assert result.exit_code == 0, result.exception
        assert not result.output


class TestDeleteContext:
    def test_deletes_one_exact_name_and_rescanning_assigns_fresh_ids(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        name = "-test "
        survivors = check_payloads(cli, scanned, "query")
        check_payloads(cli, scanned, "scan", "--check", "audit", context=name)
        check_payloads(cli, scanned, "mark", "failed", "--all", "--report", "details", context=name)
        previous = check_payloads(cli, scanned, "query", context=name)
        path = tmp_path / "depmesh.toml"
        configuration = path.read_bytes()
        path.write_bytes(b"\xff")

        for expected in [2, 0]:
            result = CliRunner().invoke(cli, [*scanned, "-p", "automation", "context", "delete", "--", name])

            assert result.exit_code == 0, result.stdout
            assert not result.stderr
            assert cell_payloads(json_lines(result.stdout)) == [
                {"type": "context_delete", "records_removed": expected, "content": None}
            ]
        path.write_bytes(configuration)
        assert check_payloads(cli, scanned, "query") == survivors
        assert check_payloads(cli, scanned, "query", context=name) == []
        check_payloads(cli, scanned, "scan", "--check", "audit", context=name)
        fresh = check_payloads(cli, scanned, "query", context=name)
        assert {row["record_id"] for row in fresh}.isdisjoint(row["record_id"] for row in previous)
        for old, new in zip(previous, fresh, strict=True):
            assert new == {**old, "record_id": new["record_id"], "status": "pending", "report": None}

    def test_rejects_an_empty_name_before_deletion(self, cli: click.Command, scanned: list[str]) -> None:
        before = check_payloads(cli, scanned, "query")

        result = CliRunner().invoke(cli, [*scanned, "-p", "automation", "context", "delete", ""])

        assert result.exit_code == 1
        assert not result.stderr
        assert_error_cells(
            json_lines(result.stdout), [cli_errors.InvalidArguments(reason="Supply a nonempty context name.")]
        )
        assert check_payloads(cli, scanned, "query") == before

    @pytest.mark.parametrize("arguments", [[], ["test", "other"], ["test", "--all"], ["--context", "test"]])
    def test_requires_one_positional_name_without_filters(
        self, cli: click.Command, scanned: list[str], arguments: list[str]
    ) -> None:
        before = check_payloads(cli, scanned, "query")

        result = CliRunner().invoke(cli, [*scanned, "-p", "automation", "context", "delete", *arguments])

        assert result.exit_code == 2
        assert not result.stdout
        assert result.stderr
        assert check_payloads(cli, scanned, "query") == before


class TestCacheClean:
    @pytest.mark.parametrize(
        "flags, scope, recreated",
        [([], "project", (2, 0)), (["--global"], "global", (0, 0)), (["--all"], "all", (2, 2))],
    )
    def test_removes_only_selected_entries_without_loading_configuration(
        self, cli: click.Command, tmp_path: Path, flags: list[str], scope: str, recreated: tuple[int, int]
    ) -> None:
        cache = CacheRootPath(tmp_path / "cache")
        options = ["--cache-dir", str(cache), "-p", "automation"]
        first = tmp_path / "first/project"
        second = tmp_path / "second/project"

        def scan(root: Path) -> int:
            result = CliRunner().invoke(
                cli, [*options, "--config", str(root / "depmesh.toml"), "checks", "scan", "--context", "test"]
            )
            assert result.exit_code == 0, result.stdout
            (summary,) = cell_payloads(json_lines(result.stdout))
            assert summary["statuses"] == {"pending": 2}
            assert summary["records_removed"] == 0
            created = summary["records_created"]
            assert isinstance(created, int)
            return created

        for root in (first, second):
            write_project(root)
            with (root / "depmesh.toml").open("a", encoding="utf-8") as config:
                config.write(f'\n[checks.audit]\nrelation = "tests"\n{CHECK_STATUSES}\n')
            assert scan(root) == 2

        with ToolCache(root=cache, timeout=0).global_entry() as acquired:
            shared = acquired.unwrap()
        unrelated = cache / "notes"
        unrelated.write_text("preserve")
        selected = first / "custom.toml"
        if not flags:
            selected.write_bytes(b"\xff")

        for outcome in ("cleaned", "unchanged"):
            result = CliRunner().invoke(cli, [*options, "--config", str(selected), "cache", "clean", *flags])

            assert result.exit_code == 0, result.stdout
            assert cell_payloads(json_lines(result.stdout)) == [
                {
                    "type": "cache",
                    "operation": "clean",
                    "scope": scope,
                    "cache_dir": str(cache),
                    "outcome": outcome,
                    "content": None,
                }
            ]
            assert unrelated.read_text() == "preserve"
            assert shared.exists() == (scope == "project")

        assert (scan(first), scan(second)) == recreated

    @staticmethod
    @pytest.mark.parametrize(
        "flags, exit_code, code", [([], 2, "config_not_found"), (["--global", "--all"], 1, "invalid_arguments")]
    )
    def test_invalid_scope_or_project_fails_before_cleanup(
        cli: click.Command,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        flags: list[str],
        exit_code: int,
        code: str,
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)
        cache = tmp_path / "cache"
        options = ["--cache-dir", str(cache), "--config", "missing.toml", "-p", "automation"]

        result = CliRunner().invoke(cli, [*options, "cache", "clean", *flags])

        assert result.exit_code == exit_code
        (error,) = cell_payloads(json_lines(result.stdout))
        assert error["code"] == code
        assert not cache.exists()

    def test_help_explains_scope_and_data_loss(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["cache", "clean", "--help"])

        assert result.exit_code == 0
        help_text = " ".join(result.stdout.split())
        assert "--global" in help_text
        assert "--all" in help_text
        assert "project" in help_text
        assert "pending" in help_text
        assert "retained" in help_text
        assert "without confirmation" in help_text


class TestSkill:
    def test_human_protocol(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["-p", "human", "skill"])

        assert result.exit_code == 0
        assert result.stderr == ""
        assert result.stdout.startswith("document: usage\n\n")
        assert "# `depmesh` Usage\n" in result.stdout

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    @pytest.mark.parametrize("content", [None, b"\xff"])
    def test_unreadable_document_reports_shared_error(
        self, cli: click.Command, tmp_path: Path, mocker: MockerFixture, protocol: str, content: bytes | None
    ) -> None:
        fixtures = tmp_path / "fixtures"
        fixtures.mkdir()
        if content is not None:
            (fixtures / "usage.md").write_bytes(content)
        mocker.patch("llm_tool_cli.skills.fixtures.importlib.resources.files", return_value=tmp_path)

        result = CliRunner().invoke(cli, ["-p", protocol, "skill"])

        assert result.exit_code == 3
        if protocol == "automation":
            records = cell_payloads(json_lines(result.stdout))
            assert len(records) == 1
            record = records[0]
            assert record["type"] == "error"
            assert record["document"] == "usage"
            assert record["code"] == "skill_unreadable"
            assert record["reason"]
            assert record["content"]
            assert result.stderr == ""
        else:
            assert result.stderr == ""
            separator = "=" if protocol == "llm" else ": "
            assert ("kind=error\n" if protocol == "llm" else "Error: ") in result.stdout
            assert f"code{separator}skill_unreadable\n" in result.stdout
            assert f"document{separator}usage\n" in result.stdout

    def test_skill_defaults_to_llm_protocol(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["skill"])

        assert result.exit_code == 0
        assert result.output.startswith("--DEPMESH-CELL ")
        assert "type=skill\n" in result.output
        assert "# `depmesh` Usage\n" in result.output

    @pytest.mark.parametrize("document", ["usage", "configuration", "initialization"])
    def test_skill_documents_refer_to_migrations(self, cli: click.Command, document: str) -> None:
        result = CliRunner().invoke(cli, ["skill", document])

        assert result.exit_code == 0
        assert result.output.startswith("--DEPMESH-CELL ")
        assert f"# `depmesh` {document.title()}\n" in result.output
        assert "depmesh -p llm skill migrations" in result.output

    def test_skill_rejects_unknown_document(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["skill", "missing"])

        assert result.exit_code != 0
        assert "usage" in result.output
        assert "configuration" in result.output
        assert "initialization" in result.output

    def test_skill_automation_protocol(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["--protocol", "automation", "skill"])

        assert result.exit_code == 0
        assert json.loads(result.output)["type"] == "skill"

    @pytest.mark.parametrize("document", list(SkillDocument))
    def test_skill_automation_protocol_includes_selected_document(
        self, cli: click.Command, tmp_path: Path, document: SkillDocument
    ) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text("version = 1\n", encoding="utf-8")

        result = CliRunner().invoke(cli, ["--config", str(config_path), "-p", "automation", "skill", document])

        assert result.exit_code == 0
        assert result.stderr == ""
        records = cell_payloads(json_lines(result.stdout))
        assert len(records) == 1
        assert records[0]["type"] == "skill"
        assert records[0]["document"] == document
        expected = read_skill_fixture(document)
        assert expected.startswith("# `depmesh` ")
        assert records[0]["content"] == expected

    def test_usage_check_examples_match_the_configuration_fixture(self, cli: click.Command, tmp_path: Path) -> None:
        configuration = read_skill_fixture(SkillDocument.configuration)
        examples = re.findall(r"```toml\n(.*?)\n```", configuration, re.DOTALL)
        checks = next(example for example in examples if "[checks.strict_consistency]" in example)
        path = tmp_path / "depmesh.toml"
        path.write_text(f"{examples[0]}\n{checks}\n", encoding="utf-8")
        touch(tmp_path / "src/app.py")
        touch(tmp_path / "specs/python.md")
        usage = read_skill_fixture(SkillDocument.usage)
        blocks = re.findall(r"```jsonl\n(.*?)\n```", usage, re.DOTALL)
        records = [json.loads(line) for block in blocks for line in block.splitlines()]
        (expected,) = [record for record in records if record["type"] == "check_scan"]
        del expected["id"]

        check_options = ["--config", str(path), "--cache-dir", str(tmp_path / "cache")]
        options = [*check_options, "-p", "automation"]
        result = CliRunner().invoke(
            cli, [*options, "checks", "scan", "--context", "test", "--check", "strict_consistency"]
        )

        assert result.exit_code == 0, result.stdout
        assert cell_payloads(json_lines(result.stdout)) == [expected]

        (expected_summary,) = [
            record
            for record in records
            if record["type"] == "check_summary" and record["checks"][0]["check"] == "strict_consistency"
        ]
        del expected_summary["id"]
        summary = CliRunner().invoke(
            cli,
            [
                *options,
                "checks",
                "summary",
                "--context",
                "test",
                "--check",
                "strict_consistency",
                "--status",
                "pending",
            ],
        )
        assert summary.exit_code == 0, summary.stdout
        assert cell_payloads(json_lines(summary.stdout)) == [expected_summary]

        (expected_record,) = [record for record in records if record["type"] == "check_record"]
        del expected_record["id"]
        queried = CliRunner().invoke(
            cli,
            [
                *options,
                "checks",
                "query",
                "--context",
                "test",
                "--check",
                "strict_consistency",
                "--status",
                "pending",
                "--limit",
                "1",
            ],
        )

        assert queried.exit_code == 0, queried.stdout
        assert cell_payloads(json_lines(queried.stdout)) == [expected_record]

        (expected_mark,) = [record for record in records if record["type"] == "check_mark"]
        del expected_mark["id"]
        marked = CliRunner().invoke(
            cli,
            [
                *options,
                "checks",
                "mark",
                "--context",
                "test",
                "failed",
                "--record",
                str(expected_record["record_id"]),
                "--status",
                "pending",
                "--report",
                "Missing validation",
            ],
        )
        assert marked.exit_code == 0, marked.stdout
        assert cell_payloads(json_lines(marked.stdout)) == [expected_mark]

        (expected_delete,) = [record for record in records if record["type"] == "check_delete"]
        del expected_delete["id"]
        (tmp_path / "src/app.py").write_text("changed")
        selected = ["--check", "strict_consistency"]
        check_payloads(cli, check_options, "scan", *selected)
        assert check_payloads(cli, check_options, "delete", "--outdated", *selected) == [expected_delete]
        assert check_payloads(cli, check_options, "query", "--outdated", *selected) == []

    def test_migrations_lists_every_step_to_the_supported_version(self) -> None:
        starter = resources.files("depmesh.workspace").joinpath("fixtures", "base_config.toml")
        version = Config.model_validate(tomllib.loads(starter.read_text(encoding="utf-8"))).version
        steps = [f"migration-{source}-to-{source + 1}" for source in range(1, version)]

        index = read_skill_fixture(SkillDocument.migrations)

        assert re.findall(r"depmesh -p llm skill (migration-[\w-]+)", index) == steps
        assert {doc.value for doc in SkillDocument if doc.startswith("migration-")} == set(steps)

    @staticmethod
    @pytest.mark.parametrize(
        ("relation", "reverse", "endpoints", "other_files"),
        [
            ("governs", "governed_by", ("@/specs/python.md", "@/src/app.py"), []),
            (
                "tested_by",
                "tests",
                ("@/src/app.py", "@/src/tests/test_app.py"),
                ["@/src/other.py", "@/src/tests/test_other.py"],
            ),
        ],
    )
    def test_migration_1_to_2_examples_preserve_dependency_pairs(
        cli: click.Command,
        tmp_path: Path,
        relation: str,
        reverse: str,
        endpoints: tuple[str, str],
        other_files: list[str],
    ) -> None:
        guide = read_skill_fixture(SkillDocument.migration_1_to_2)
        examples = re.findall(r"```toml\n(.*?)\n```", guide, re.DOTALL)
        pairs = zip(examples[::2], examples[1::2], strict=True)
        ((before, after),) = [(old, new) for old, new in pairs if f"[relations.{relation}]" in new]
        original = tomllib.loads(before)
        assert original["version"] == 1
        assert {entry["id"] for entry in original["relations"]} == {relation, reverse}
        assert tomllib.loads(after)["version"] == 2

        config_path = tmp_path / "depmesh.toml"
        # These historical examples need only the version change for the next migration.
        config_path.write_text(after.replace("version = 2", "version = 3", 1), encoding="utf-8")
        source, target = endpoints
        for artifact in (source, target, "@/README.md", *other_files):
            touch(tmp_path / artifact.removeprefix("@/"))

        queries = {source: [(relation, target)], target: [(reverse, source)], "@/README.md": []}
        for artifact, expected in queries.items():
            result = CliRunner().invoke(
                cli, ["--config", str(config_path), "-p", "automation", "dependencies", artifact]
            )

            assert result.exit_code == 0, result.stdout
            assert [(cell["relation"], cell["dependency"]) for cell in json_lines(result.stdout)] == expected

    @pytest.mark.parametrize(
        ("relation", "artifact", "dependency"),
        [
            ("docs_Links", "@/README.md", "@/docs/guide.md"),
            ("linked_by", "@/docs/guide.md", "@/README.md"),
        ],
    )
    def test_migration_2_to_3_preserves_dependency_pair_after_renaming_identifiers(
        self, cli: click.Command, tmp_path: Path, relation: str, artifact: str, dependency: str
    ) -> None:
        guide = read_skill_fixture(SkillDocument.migration_2_to_3)
        before, after = re.findall(r"```toml\n(.*?)\n```", guide, re.DOTALL)
        original = tomllib.loads(before)
        assert original["version"] == 2
        assert original["relations"]["2_links"]["reverse_id"] == "2_linked_by"
        assert original["filesets"]["2.guides"]["properties"] == {"2_kind": "guide"}
        assert original["relations"]["2_links"]["rules"] == ['readme => 2.guides[2_kind="guide"]']

        migrated = tomllib.loads(after)
        assert migrated["filesets"]["docs.guides"]["properties"] == {"doc_kind": "guide"}
        assert migrated["relations"]["docs_Links"]["rules"] == ['readme => docs.guides[doc_kind="guide"]']

        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(after, encoding="utf-8")
        touch(tmp_path / "README.md")
        touch(tmp_path / "docs/guide.md")

        result = CliRunner().invoke(
            cli, ["--config", str(config_path), "-p", "automation", "dependencies", "-r", relation, artifact]
        )

        assert result.exit_code == 0, result.stdout
        assert cell_payloads(json_lines(result.stdout)) == [
            {"type": "dependency", "relation": relation, "dependency": dependency, "state": "present", "content": None}
        ]

    def test_global_config_option_is_accepted(self, cli: click.Command, tmp_path: Path) -> None:
        result = CliRunner().invoke(cli, ["--config", str(tmp_path / "missing.toml"), "skill"])

        assert result.exit_code == 0
        assert result.output.startswith("--DEPMESH-CELL ")
        assert "# `depmesh` Usage\n" in result.output


class TestInit:
    @pytest.mark.parametrize(
        "text, code", [("version =", "config_invalid_toml"), ("version = 2", "config_validation_failed")]
    )
    def test_invalid_starter_is_not_published_as_a_project(
        self, cli: click.Command, mocker: MockerFixture, tmp_path: Path, text: str, code: str
    ) -> None:
        fixtures = tmp_path / "fixtures"
        fixtures.mkdir()
        (fixtures / "base_config.toml").write_text(text, encoding="utf-8")
        mocker.patch("llm_tool_cli.config.files.importlib.resources.files", return_value=tmp_path)
        path = tmp_path / "depmesh.toml"

        result = CliRunner().invoke(cli, ["--config", str(path), "-p", "automation", "init"])

        assert result.exit_code == 2
        assert [record["code"] for record in json_lines(result.stdout)] == [code]
        assert path.read_text(encoding="utf-8") == text
        assert not project_config.is_set()

    def test_parent_config_is_not_reused(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        parent_config = tmp_path / "depmesh.toml"
        parent_config.write_text("version = 3", encoding="utf-8")
        project = tmp_path / "project"
        project.mkdir()
        monkeypatch.chdir(project)

        result = CliRunner().invoke(cli, ["-p", "automation", "init"])

        assert result.exit_code == 0
        assert (project / "depmesh.toml").is_file()
        assert parent_config.read_text(encoding="utf-8") == "version = 3"
        assert cell_payloads(json_lines(result.stdout)) == [
            {
                "type": "operation_succeeded",
                "path": str(project / "depmesh.toml"),
                "content": "Configuration created.",
            }
        ]
        assert not result.stderr

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    @pytest.mark.parametrize("content", [None, b"\xff"])
    def test_template_failure_uses_shared_configuration_error(
        self, cli: click.Command, mocker: MockerFixture, tmp_path: Path, protocol: str, content: bytes | None
    ) -> None:
        fixtures = tmp_path / "fixtures"
        fixtures.mkdir()
        if content is not None:
            (fixtures / "base_config.toml").write_bytes(content)
        mocker.patch("llm_tool_cli.config.files.importlib.resources.files", return_value=tmp_path)
        config_path = tmp_path / "depmesh.toml"

        result = CliRunner().invoke(cli, ["--config", str(config_path), "-p", protocol, "init"])

        assert result.exit_code == 2
        assert not config_path.exists()
        if protocol == "automation":
            assert not result.stderr
            records = cell_payloads(json_lines(result.stdout))
            assert len(records) == 1
            record = records[0]
            assert record["type"] == "error"
            assert record["code"] == "config_template_unreadable"
            assert record["path"] == str(config_path)
            assert record["template"] == "base_config.toml"
            assert record["reason"]
            assert record["content"]
        else:
            assert not result.stderr
            separator = ": " if protocol == "human" else "="
            assert ("Error: " if protocol == "human" else "kind=error\n") in result.stdout
            assert f"code{separator}config_template_unreadable\n" in result.stdout
            assert f"path{separator}{config_path}\n" in result.stdout
            assert f"template{separator}base_config.toml\n" in result.stdout

    @pytest.mark.parametrize("protocol", ["llm", "automation"])
    def test_success_respects_protocol(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protocol: str
    ) -> None:
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["-p", protocol, "init"])

        assert result.exit_code == 0
        assert result.stderr == ""
        assert (tmp_path / "depmesh.toml").is_file()
        if protocol == "automation":
            assert cell_payloads(json_lines(result.stdout)) == [
                {
                    "type": "operation_succeeded",
                    "path": str(tmp_path / "depmesh.toml"),
                    "content": "Configuration created.",
                }
            ]
        else:
            assert result.stdout.startswith("--DEPMESH-CELL ")
            assert "kind=operation_succeeded\n" in result.stdout
            assert "type=operation_succeeded\n" in result.stdout
            assert f"path={tmp_path / 'depmesh.toml'}\n" in result.stdout
            assert "Configuration created.\n" in result.stdout

    def test_expands_home_in_config_path(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home_dir = tmp_path / "home"
        home_dir.mkdir()
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("HOME", str(home_dir))

        result = CliRunner().invoke(cli, ["--config", "~/custom.toml", "init"])

        assert result.exit_code == 0
        assert f"path: {home_dir / 'custom.toml'}\n" in result.stdout
        assert "Configuration created.\n" in result.stdout
        assert (home_dir / "custom.toml").is_file()

    def test_creates_default_config(self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["init"])

        config_path = tmp_path / "depmesh.toml"
        assert result.exit_code == 0
        assert f"path: {config_path}\n" in result.output
        assert "Configuration created.\n" in result.output
        config = config_path.read_text(encoding="utf-8")
        assert config.startswith("version = 3\n")
        assert "[relations.governs]" in config
        assert 'reverse_id = "governed_by"' in config
        assert "# [checks.conformance]" in config.splitlines()

    def test_uses_global_config_path(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["--config", "custom.toml", "init"])

        assert result.exit_code == 0
        assert (tmp_path / "custom.toml").is_file()
        assert f"path: {tmp_path / 'custom.toml'}\n" in result.stdout

    def test_does_not_overwrite_existing_config(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text("version = 1\n", encoding="utf-8")

        result = CliRunner().invoke(cli, ["init"])

        assert result.exit_code == 2
        assert "File exists" in result.stdout
        assert result.stderr == ""
        assert config_path.read_text(encoding="utf-8") == "version = 1\n"


class TestVersion:
    @pytest.mark.parametrize("protocol", [None, "human", "llm", "automation"])
    def test_version_output(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protocol: str | None
    ) -> None:
        monkeypatch.chdir(tmp_path)
        options = [] if protocol is None else ["-p", protocol]

        result = CliRunner().invoke(cli, [*options, "version"])

        assert result.exit_code == 0
        assert not result.stderr
        version = metadata.version("depmesh")
        if protocol == "automation":
            assert cell_payloads(json_lines(result.stdout)) == [
                {"type": "version", "version": version, "content": None}
            ]
        elif protocol == "llm":
            assert normalize_cell_ids(result.stdout) == (
                f"--DEPMESH-CELL <id> BEGIN--\nkind=version\ntype=version\nversion={version}\n"
                "--DEPMESH-CELL <id> END--\n"
            )
        else:
            assert result.stdout == f"version: {version}\n\n"

    @pytest.mark.parametrize("content", [None, "not valid TOML"])
    def test_global_options_are_accepted(self, cli: click.Command, tmp_path: Path, content: str | None) -> None:
        config_path = tmp_path / "depmesh.toml"
        if content is not None:
            config_path.write_text(content, encoding="utf-8")

        result = CliRunner().invoke(
            cli,
            ["--config", str(config_path), "--protocol", "automation", "version"],
        )

        assert result.exit_code == 0
        assert not result.stderr
        assert cell_payloads(json_lines(result.stdout)) == [
            {"type": "version", "version": metadata.version("depmesh"), "content": None}
        ]


class TestMain:
    @pytest.fixture
    def initialized_settings(self, isolated_settings: None) -> None:
        """Keep the tool name unset so main must initialize it."""

    def test_success(self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        monkeypatch.setattr(sys, "argv", ["depmesh", "version"])

        with pytest.raises(SystemExit) as exit_info:
            main()

        assert exit_info.value.code == 0
        captured = capsys.readouterr()
        assert not captured.err
        assert captured.out == f"version: {metadata.version('depmesh')}\n\n"

    def test_registers_declaration_validation(
        self, tmp_path: Path, mocker: MockerFixture, capsys: pytest.CaptureFixture[str]
    ) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text('version = 3\n[relations.links]\nreverse_id = "links"\n', encoding="utf-8")
        mocker.patch.object(sys, "argv", ["depmesh", "--config", str(path), "-p", "automation", "relations"])

        with pytest.raises(SystemExit) as caught:
            main()

        assert caught.value.code == 2
        captured = capsys.readouterr()
        assert not captured.err
        (record,) = cell_payloads(json_lines(captured.out))
        assert record["code"] == "duplicate_relation_id"
        assert record["relation"] == "links"

    def test_initializes_name_before_parsing(self, mocker: MockerFixture, capsys: pytest.CaptureFixture[str]) -> None:
        mocker.patch.object(sys, "argv", ["depmesh", "--protocol", "invalid", "version"])

        for _ in range(2):
            with pytest.raises(SystemExit) as caught:
                main()

            assert caught.value.code == 1
            captured = capsys.readouterr()
            assert not captured.err
            assert captured.out.startswith("--DEPMESH-CELL ")
            assert "code=invalid_arguments\n" in captured.out
