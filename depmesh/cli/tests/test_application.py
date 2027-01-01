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
from contextvars import copy_context
from datetime import datetime, timedelta
from importlib import metadata, resources
from io import BytesIO, TextIOWrapper
from pathlib import Path

import click
import pytest
from click.testing import CliRunner
from llm_tool_cli.cli import errors as cli_errors
from llm_tool_cli.config import errors as config_errors
from llm_tool_cli.config.project import ProjectConfig, project_config
from llm_tool_cli.core import errors as shared_errors
from llm_tool_cli.core import settings
from llm_tool_cli.core.errors import EnvironmentErrors
from llm_tool_cli.core.result import Err, Result, UnwrapErrError, UnwrapError
from llm_tool_cli.file_locks.errors import Timeout
from llm_tool_cli.output import StreamOutputEmitter
from llm_tool_cli.paths import CacheRootPath, PathInput, PathSegment, ProjectConfigPath
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from llm_tool_cli.protocol import Protocol
from llm_tool_cli.protocol.tests.helpers import assert_error_cells, cell_payloads
from llm_tool_cli.runtime import RuntimeConfig, runtime_config
from llm_tool_cli.tool_cache import ToolCache
from pytest_mock import MockerFixture

from depmesh.cli.application import (
    _read_file_list,
    _read_report,
    _report_value,
    _single_option,
    _task_fields,
    _task_filters,
    _task_selection,
    _validate_config,
    _validate_report,
    _validate_update_scope,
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
from depmesh.policies.entities import (
    ActionRequestId,
    EndpointMatch,
    FilesetExpression,
    PolicyName,
    TaskField,
    TaskFilters,
    TaskId,
    TaskSelection,
    TaskStatus,
)
from depmesh.policies.errors import UnknownPolicy
from depmesh.processing.tests.helpers import fake_codex
from depmesh.runtime import commands
from depmesh.skills.entities import SkillDocument
from depmesh.storage import Storage, known_pairs, storage
from depmesh.tasks.errors import StatusNotAllowed, TaskNotCurrent
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace

STATUS_TABLE = """[statuses]
pending = "No result yet."
suspected = "Review needed."
failed = "Failed."
passed = "Passed."
"""
STATUS_LIST = 'statuses = ["passed", "failed", "pending"]'
POLICY_STATUSES = STATUS_LIST + """
processors.assess.kind = "action_request"
processors.assess.input = ["pending"]
processors.assess.output = ["passed", "failed"]
processors.assess.text = "Review {policy} {task_id} for {source} and {target}."
"""


def normalize_cell_ids(text: str) -> str:
    return re.sub(
        r"(?m)^(--DEPMESH-CELL )[A-Za-z0-9_-]{22}( BEGIN--| END--)$",
        r"\1<id>\2",
        text,
    )


def json_lines(text: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in text.splitlines()]


def processing_payloads(text: str) -> list[dict[str, object]]:
    return [cell for cell in cell_payloads(json_lines(text)) if cell["type"] != "journal"]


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
""" + STATUS_TABLE,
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
    @pytest.mark.parametrize(
        "option", ["--mode", "--context", "--directory", "--files-from", "--policy", "--relation", "-r"]
    )
    def test_task_commands_reject_unsupported_options(self, cli: click.Command, command: str, option: str) -> None:
        result = CliRunner().invoke(cli, ["tasks", command, option, "default"])

        assert result.exit_code == 2
        assert not result.stdout
        assert option in result.stderr

    @pytest.mark.parametrize(
        "arguments",
        [
            ["dependencies", "@/src/a.py"],
            ["relations"],
            ["policies"],
            ["filesets", "list"],
            ["filesets", "members", "sources"],
            ["filesets", "inspect", "@/src/a.py"],
            ["tasks", "scan", "--all"],
            ["tasks", "process", "audit"],
            ["tasks", "summary"],
            ["tasks", "query"],
            ["tasks", "mark", "pending", "--all"],
            ["tasks", "delete", "--all"],
            ["tasks", "delete-unconfigured"],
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
        uses_workspace = command in ("dependencies", "relations", "policies", "filesets", "tasks")
        uses_project = uses_workspace or command == "init" or arguments == ["cache", "clean"]
        processing = arguments[:2] == ["tasks", "process"]
        if uses_workspace:
            write_project(tmp_path)
            if processing:
                with path.open("a", encoding="utf-8") as config:
                    config.write(f'\n[policies.audit]\nrelation = "tests"\n{POLICY_STATUSES}\n')
        elif arguments == ["cache", "clean"]:
            path.write_bytes(b"\xff")
        observed: list[ProjectConfig | None] = []
        write = StreamOutputEmitter.flush

        def observe(emitter: StreamOutputEmitter) -> None:
            assert settings.static_config.get().tool_name == "depmesh"
            assert runtime_config.get().protocol == Protocol.automation
            assert runtime_config.get().cache.root == cache_dir
            observed.append(project_config.get() if project_config.is_set() else None)
            assert fileset_cache.is_set() == uses_workspace
            assert storage.is_set() == uses_workspace
            if uses_workspace:
                assert tuple(sorted(workspace.get().catalog.definitions)) == ("sources", "tests")
            else:
                assert not workspace.is_set()
            write(emitter)

        mocker.patch.object(StreamOutputEmitter, "flush", autospec=True, side_effect=observe)
        options = ["--config", str(path), "--cache-dir", str(cache_dir), "-p", "automation"]
        previous = RuntimeConfig(
            protocol=Protocol.llm, cache=ToolCache(root=CacheRootPath(tmp_path / "previous-cache"))
        )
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
        # Hidden tasks can exist even when the configuration has no policies.
        assert cache_dir.exists() == (processing or arguments == ["tasks", "delete-unconfigured"])

    def test_scan_holds_storage_through_output_and_releases_it_after_success_or_failure(
        self, cli: click.Command, tmp_path: Path, mocker: MockerFixture
    ) -> None:
        write_project(tmp_path)
        path = tmp_path / "depmesh.toml"
        with path.open("a", encoding="utf-8") as config:
            config.write(f'\n[policies.audit]\nrelation = "tests"\n{POLICY_STATUSES}\n')
        cache = ToolCache(root=CacheRootPath(tmp_path / "cache"))
        options = ["--config", str(path), "--cache-dir", str(cache.root), "-p", "automation"]
        arguments = [*options, "tasks", "scan", "--all"]
        observed: list[Storage] = []
        flush = StreamOutputEmitter.flush

        def try_writer_lock() -> Result[None]:
            with project_config.scope(ProjectConfig(config_path=ProjectConfigPath(path))):
                with cache.project_lock(name=PathSegment("write"), timeout=0) as acquired:
                    return acquired

        def observe(emitter: StreamOutputEmitter) -> None:
            observed.append(storage.get())
            assert pool.submit(try_writer_lock).result().is_err(Timeout)
            known_pairs(PolicyName("audit"), paths=None).unwrap()
            flush(emitter)

        mocker.patch.object(StreamOutputEmitter, "flush", autospec=True, side_effect=observe)
        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            closing(Storage(writing=True)) as previous,
            storage.scope(previous),
        ):
            successful = CliRunner().invoke(cli, arguments)
            assert successful.exit_code == 0, successful.exception
            assert storage.get() is previous
            assert pool.submit(try_writer_lock).result().is_ok()

            # The second scan finds an empty capture for the required module property.
            touch(tmp_path / "tests/test_.py")
            failed = CliRunner().invoke(cli, arguments)
            assert failed.exit_code == 2, failed.exception
            assert [record["code"] for record in json_lines(failed.stdout)] == ["required_property_binding"]
            assert storage.get() is previous
            assert pool.submit(try_writer_lock).result().is_ok()

        first, second = observed
        assert first is not second
        assert first is not previous and second is not previous

    @pytest.mark.parametrize(
        "arguments",
        [
            ["tasks", "scan", "audit"],
            ["tasks", "process", "audit"],
            ["tasks", "mark", "failed", "audit"],
            ["tasks", "delete", "audit"],
            ["tasks", "delete-unconfigured"],
            ["complete-action-request", "AR-42-Q", "passed", "--no-continue"],
        ],
    )
    def test_writers_report_a_busy_project_without_changing_tasks(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, arguments: list[str]
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        cache = ToolCache(root=CacheRootPath(tmp_path / "cache"))
        project = ProjectConfig(config_path=ProjectConfigPath(tmp_path / "depmesh.toml"))
        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            project_config.scope(project),
            cache.project_lock(name=PathSegment("write"), timeout=0) as acquired,
        ):
            acquired.unwrap()
            path = cache.project_entry().unwrap() / "write.lock"
            args = [*scanned, "-p", "automation", *arguments]
            result = pool.submit(copy_context().run, CliRunner().invoke, cli, args).result()

        assert result.exit_code == 3, (result.exception, result.stdout)
        assert not result.stderr
        if arguments[:2] == ["tasks", "process"]:
            (error,) = processing_payloads(result.stdout)
        else:
            (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "lock_timeout")
        assert (error["path"], error["timeout"]) == (str(path), "0.0")
        assert "retry" in str(error["content"])
        assert task_payloads(cli, scanned, "query") == before

    def test_writer_allows_summaries_and_scans_in_another_project(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        cache = ToolCache(root=CacheRootPath(tmp_path / "cache"))
        project = ProjectConfig(config_path=ProjectConfigPath(tmp_path / "depmesh.toml"))
        other = tmp_path / "other"
        write_project(other)
        (other / "depmesh.toml").write_bytes((tmp_path / "depmesh.toml").read_bytes())
        options = ["--config", str(other / "depmesh.toml"), "--cache-dir", str(cache.root)]
        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            project_config.scope(project),
            cache.project_lock(name=PathSegment("write"), timeout=0) as acquired,
        ):
            acquired.unwrap()
            (summary,) = pool.submit(copy_context().run, task_payloads, cli, scanned, "summary").result()
            (scan,) = pool.submit(copy_context().run, task_payloads, cli, options, "scan", "--all").result()

        assert summary["statuses"] == {"pending": 4}
        assert scan["tasks_created"] == 4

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
            assert "Canonical" not in result.stdout
            assert "kind=relations" not in result.stdout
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
        assert "Canonical" in result.stdout
        assert "tests" in result.stdout and "tested_by" in result.stdout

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
            ProjectFailure(message="project failure", context="local"),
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
    @pytest.mark.parametrize("command", ["deps", "rels", "context"])
    def test_rejects_unknown_commands(self, cli: click.Command, command: str) -> None:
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

    @pytest.mark.parametrize("command", [["dependencies"], ["filesets", "inspect"]])
    def test_help_shows_that_artifact_arguments_can_repeat(self, cli: click.Command, command: list[str]) -> None:
        result = CliRunner().invoke(cli, [*command, "--help"])

        assert result.exit_code == 0
        assert "ARTIFACT..." in result.stdout

    def test_root_help_describes_project_commands(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["--help"])

        assert result.exit_code == 0
        commands = result.stdout.partition("Commands")[2]
        for name, description in [
            ("init", "configuration"),
            ("dependencies", "artifacts"),
            ("relations", "canonical"),
            ("policies", "processor"),
        ]:
            assert any(name in line.split() and description in line for line in commands.splitlines())

    @pytest.mark.parametrize("command", ["scan", "summary", "query", "mark", "delete"])
    def test_task_help_shows_policy_arguments_and_supported_scopes(self, cli: click.Command, command: str) -> None:
        result = CliRunner().invoke(cli, ["tasks", command, "--help"])

        assert result.exit_code == 0
        help_text = " ".join(result.stdout.replace("│", " ").split())
        assert ("STATUS [POLICY...]" if command == "mark" else "[POLICY...]") in help_text
        assert "--policy" not in help_text
        assert "--relation" not in help_text
        options = set(help_text.partition("Options")[2].split())
        assert ("--all" in options) == (command in {"scan", "mark", "delete"})
        assert ("--allow-late" in options) == (command == "mark")
        assert ("--obsolete" in options) == (command in {"query", "delete"})
        assert "--unconfigured" not in options
        if command != "scan":
            assert "Pending tasks never match" in help_text
        if command == "query":
            assert "count as unresolved" in help_text
            assert "processor inputs" in help_text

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
        "policy",
        [
            "",
            f'[policies.coverage]\nrelation = "tested_by"\n{POLICY_STATUSES}\nfiles = "probe"\n',
        ],
        ids=["unused", "policy_fileset"],
    )
    def test_discovers_dependencies_without_running_unused_fileset_commands(
        self, cli: click.Command, tmp_path: Path, policy: str
    ) -> None:
        write_project(tmp_path)
        config_path = tmp_path / "depmesh.toml"
        marker = tmp_path / "command-ran"
        command = [sys.executable, "-c", f"from pathlib import Path\nPath({str(marker)!r}).touch()"]
        with config_path.open("a", encoding="utf-8") as config:
            config.write(f"\n[filesets.probe]\ncommand = {json.dumps(command)}\n{policy}")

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
    def test_preserves_symlink_name_for_all_input_spellings(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
    ) -> None:
        write_project(tmp_path)
        link = tmp_path / "src/link.py"
        link.symlink_to(tmp_path / "src/a.py")
        touch(tmp_path / "tests/test_link.py")
        monkeypatch.chdir(tmp_path)
        value = {"identifier": "@/src/link.py", "relative": "src/link.py", "absolute": str(link)}[spelling]

        result = CliRunner().invoke(cli, ["-p", "automation", "dependencies", value])

        assert result.exit_code == 0, result.stdout
        (dependency,) = cell_payloads(json_lines(result.stdout))
        assert (dependency["dependency"], dependency["state"]) == ("@/tests/test_link.py", "present")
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
        (tmp_path / "alias").symlink_to(tmp_path / ".hidden")
        (tmp_path / "broken.py").symlink_to(tmp_path / "absent")
        (tmp_path / "cycle").symlink_to(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["-p", "automation", "dependencies", "@/input"])

        assert result.exit_code == 0
        assert [r["dependency"] for r in json_lines(result.stdout)] == [
            "@/.hidden/a.py",
            "@/alias/a.py",
            "@/link.py",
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
    @pytest.mark.parametrize("dangling", [False, True])
    def test_reports_explicit_missing_dependency(
        self, cli: click.Command, tmp_path: Path, protocol: str, dangling: bool
    ) -> None:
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
        if dangling:
            (tmp_path / "missing.py").symlink_to(tmp_path / "absent")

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
    def test_target_symlink_loop_reports_a_filesystem_error(
        self, cli: click.Command, tmp_path: Path, protocol: str
    ) -> None:
        write_project(tmp_path)
        link = tmp_path / "loop"
        link.symlink_to(link)
        target = link / "a.py"

        result = CliRunner().invoke(
            cli, ["--config", str(tmp_path / "depmesh.toml"), "-p", protocol, "dependencies", str(target)]
        )

        assert result.exit_code == 3
        assert not result.stderr
        if protocol == "automation":
            diagnostic = json.loads(result.stdout)
            assert diagnostic["code"] == "path_resolution_failed"
            assert diagnostic["path"] == str(target)
            assert "cause" not in diagnostic
        else:
            assert "path_resolution_failed" in result.stdout
            assert str(target) in result.stdout

    @pytest.mark.parametrize("explicit", [False, True])
    def test_config_symlink_uses_the_directory_containing_the_link(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, explicit: bool
    ) -> None:
        target_root = tmp_path / "target"
        write_project(target_root)
        project = tmp_path / "project"
        touch(project / "src/local.py")
        touch(project / "tests/test_local.py")
        config_path = project / "depmesh.toml"
        config_path.symlink_to(target_root / "depmesh.toml")
        monkeypatch.chdir(project / "src")
        arguments = ["--config", str(config_path)] if explicit else []

        result = CliRunner().invoke(cli, [*arguments, "-p", "automation", "dependencies", "local.py"])

        assert result.exit_code == 0, result.stdout
        (dependency,) = cell_payloads(json_lines(result.stdout))
        assert (dependency["dependency"], dependency["state"]) == ("@/tests/test_local.py", "present")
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

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_reports_each_unknown_relation_once_in_request_order_without_dependencies(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protocol: str
    ) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)
        previous = construct_workspace(
            Config.model_validate({"version": 3, "relations": {"Tests": {"reverse_id": "tested_by"}}})
        )

        with workspace.scope(previous):
            filters = ["--relation", "Tests", "-r", "tests", "-r", "Absent", "-r", "Tests"]
            result = CliRunner().invoke(cli, ["-p", protocol, "dependencies", *filters, "./src/a.py"])
            assert workspace.get() is previous

        assert result.exit_code == 1
        assert not result.stderr
        if protocol == "automation":
            errors = cell_payloads(json_lines(result.stdout))
            assert [(error["type"], error["code"], error["relation"]) for error in errors] == [
                ("error", "unknown_relation", "Tests"),
                ("error", "unknown_relation", "Absent"),
            ]
        assert result.stdout.count("unknown relation `Tests`") == 1
        assert result.stdout.count("unknown relation `Absent`") == 1
        assert result.stdout.index("unknown relation `Tests`") < result.stdout.index("unknown relation `Absent`")
        assert "depmesh relations" in result.stdout
        assert "@/tests/test_a.py" not in result.stdout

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
            ("version = 3\njobs = true\n", "jobs"),
            ('version = 3\nobsolete_pending_retention = "0s"\n', "obsolete_pending_retention"),
            (
                'version = 3\n[relations."tested_by "]\nreverse_id = "tests"\n',
                "Invalid RelationId 'tested_by '",
            ),
            (
                f'version = 3\n{STATUS_TABLE}\n[policies.2_audit]\nrelation = "governs"\n{POLICY_STATUSES}\n',
                "Invalid PolicyName '2_audit'",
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
                f'version = 3\n{STATUS_TABLE}\n[policies.audit]\nrelation = "governs"\n{POLICY_STATUSES}\n'
                'match = "invalid"\n',
                "policies.audit.match",
            ),
            (
                f'version = 3\n{STATUS_TABLE}\n[policies.audit]\nrelation = "governs"\n{POLICY_STATUSES}\n'
                'modes.default = { match = "either" }\n',
                "policies.audit.modes",
            ),
            (
                f'version = 3\n{STATUS_TABLE}\n[relations.governs]\nreverse_id = "governed_by"\n'
                '[policies.audit]\nrelation = "governs"\nstatuses = ["passed", "failed"]\n'
                'processors.check = { kind = "constant", input = ["pending"], output = ["passed"] }\n',
                "policies.audit.statuses",
            ),
            (
                f'version = 3\n{STATUS_TABLE}\n[policies.audit]\nrelation = "governs"\n{POLICY_STATUSES}\n'
                'final_statuses = ["passed", "failed"]\n',
                "policies.audit.final_statuses",
            ),
            (
                f'version = 3\n{STATUS_TABLE}\n[relations.governs]\nreverse_id = "governed_by"\n'
                f'[policies.audit]\nrelation = "governs"\n{STATUS_LIST}\n'
                '[policies.audit.processors.review]\nkind = "codex_cli"\ninput = ["pending"]\noutput = ["passed"]\n',
                "policies.audit.processors.review.prompt",
            ),
            (
                f'version = 3\n{STATUS_TABLE}\n[relations.governs]\nreverse_id = "governed_by"\n'
                f'[policies.audit]\nrelation = "governs"\n{STATUS_LIST}\n'
                '[policies.audit.processors.finish]\nkind = "constant"\ninput = ["pending"]\n'
                'output = ["passed", "failed"]\n',
                "policies.audit.processors.finish.output",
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
                'version = 3\n[statuses]\npending = "No result yet."\npassed = "Passed."\n'
                '[relations.tests]\nreverse_id = "tested_by"\n'
                f'[policies.coverage]\nrelation = "tested_by"\n{POLICY_STATUSES}\n',
                {"code": "unknown_policy_status", "status": "failed"},
                "policy `coverage`",
                "Define the status in the top-level [statuses] table",
            ),
            (
                f'version = 3\n{STATUS_TABLE}\n[relations.tests]\nreverse_id = "tested_by"\n'
                f'[policies.coverage]\nrelation = "tested_by"\n{POLICY_STATUSES}\nprerequisites = ["review"]\n',
                {"code": "unknown_policy_prerequisite", "prerequisite": "review"},
                "policy `coverage`",
                "Declare the referenced policy",
            ),
            (
                f'version = 3\n{STATUS_TABLE}\n[relations.tests]\nreverse_id = "tested_by"\n'
                f'[policies.coverage]\nrelation = "tested_by"\n{POLICY_STATUSES}\nprerequisites = ["coverage"]\n',
                {"code": "policy_self_prerequisite"},
                "policy `coverage`",
                "Remove the policy's own name",
            ),
            (
                f'version = 3\n{STATUS_TABLE}\n[relations.tests]\nreverse_id = "tested_by"\n'
                f'[policies.coverage]\nrelation = "tested_by"\n{POLICY_STATUSES}\n'
                'files = "changed"\nmatch = "source"\n',
                {"code": "unknown_policy_fileset", "fileset": "changed"},
                "policy `coverage`",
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
    def test_omitted_descriptions_leave_the_pair_in_the_listing(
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
                {
                    "type": "relation",
                    "relation": "imports",
                    "reverse_id": "imported_by",
                    "description": None,
                    "reverse_description": None,
                    "content": None,
                }
            ]
        else:
            assert "Canonical" in result.stdout and "Reverse" in result.stdout
            assert result.stdout.count("imports") == result.stdout.count("imported_by") == 1

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_no_relations_emit_nothing(self, cli: click.Command, tmp_path: Path, protocol: str) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text("version = 3\n")

        result = CliRunner().invoke(cli, ["--config", str(path), "-p", protocol, "relations"])

        assert result.exit_code == 0
        assert not result.output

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
        assert result.stdout.split() == ["Canonical", "Reverse", "nearest", "rev_nearest"]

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
        assert result.stdout.split() == ["Canonical", "Reverse", "selected", "selects"]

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
        assert result.stdout.strip().splitlines() == [
            "Canonical  Reverse",
            "tests      tested_by",
            "",
            "tests — Tests related to the input artifacts.",
            "tested_by — Artifacts tested by the input artifacts.",
        ]

    def test_llm_output(self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        write_project(tmp_path)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(cli, ["--protocol", "llm", "relations"])

        assert result.exit_code == 0
        assert normalize_cell_ids(result.output) == (
            "--DEPMESH-CELL <id> BEGIN--\n"
            "kind=relations\n"
            "media_type=text/markdown\n"
            "type=relations\n"
            "\n"
            "Canonical  Reverse\n"
            "tests      tested_by\n"
            "\n"
            "tests — Tests related to the input artifacts.\n"
            "tested_by — Artifacts tested by the input artifacts.\n"
            "--DEPMESH-CELL <id> END--\n"
        )

    def test_automation_output_preserves_descriptions(self, cli: click.Command, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            'version = 3\n[relations.tests]\nreverse_id = "tested_by"\n'
            'description = "  Tests related to the input artifacts.  "\nreverse_description = "  "\n'
            '[relations.docs]\nreverse_id = "zzz"\n',
            encoding="utf-8",
        )

        result = CliRunner().invoke(cli, ["--config", str(config_path), "--protocol", "automation", "relations"])

        assert result.exit_code == 0
        assert cell_payloads(json_lines(result.output)) == [
            {
                "type": "relation",
                "relation": "docs",
                "reverse_id": "zzz",
                "description": None,
                "reverse_description": None,
                "content": None,
            },
            {
                "type": "relation",
                "relation": "tests",
                "reverse_id": "tested_by",
                "description": "  Tests related to the input artifacts.  ",
                "reverse_description": "  ",
                "content": None,
            },
        ]

    def test_config_error_exit_code(self, cli: click.Command, tmp_path: Path) -> None:
        result = CliRunner().invoke(cli, ["--config", str(tmp_path / "missing.toml"), "relations"])

        assert result.exit_code == 2
        assert "missing.toml" in result.stdout
        assert result.stderr == ""


class TestListPolicies:
    @pytest.mark.parametrize(
        ("names", "expected"),
        [
            ([], ["audit", "review"]),
            (["review", "audit", "review"], ["audit", "review"]),
            (["audit"], ["audit"]),
        ],
    )
    def test_lists_only_requested_policies_without_running_commands_or_opening_the_cache(
        self, cli: click.Command, configured_policies: list[str], tmp_path: Path, names: list[str], expected: list[str]
    ) -> None:
        path = tmp_path / "depmesh.toml"
        script = "from pathlib import Path; Path('ran').touch()"
        config = path.read_text().replace("print('src/b.py')", script)
        command = json.dumps([sys.executable, "-c", script])
        custom = f"""{STATUS_LIST}
files = "changes"
prerequisites = ["review"]
processors.check.kind = "command"
processors.check.command = {command}
processors.check.input = ["pending"]
processors.check.output = ["failed", "passed"]
"""
        path.write_text(config.replace(POLICY_STATUSES, custom, 1))

        result = CliRunner().invoke(cli, [*configured_policies, "-p", "automation", "policies", *names])

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        assert not (tmp_path / "cache").exists()
        assert not (tmp_path / "ran").exists()
        records = cell_payloads(json_lines(result.stdout))
        assert [row["policy"] for row in records] == expected
        assert records[0] == {
            "type": "policy",
            "policy": "audit",
            "relation": "tested_by",
            "description": "Check coverage.",
            "files": "changes",
            "match": "source",
            "statuses": ["passed", "failed", "pending"],
            "prerequisites": ["review"],
            "processors": [{"name": "check", "kind": "command", "input": ["pending"], "output": ["failed", "passed"]}],
            "content": None,
        }

    @pytest.mark.parametrize(("protocol", "separator"), [("human", ": "), ("llm", "=")])
    def test_text_identifies_the_selected_policy_and_its_transitions(
        self, cli: click.Command, configured_policies: list[str], protocol: str, separator: str
    ) -> None:
        result = CliRunner().invoke(cli, [*configured_policies, "-p", protocol, "policies", "review"])

        assert result.exit_code == 0, result.stdout
        lines = result.stdout.splitlines()
        assert f"policy{separator}review" in lines
        assert f"policy{separator}audit" not in lines
        assert "assess (action_request) pending → passed, failed" in " ".join(result.stdout.split())
        assert "{task_id}" not in result.stdout

    def test_unknown_names_suppress_known_policies(self, cli: click.Command, configured_policies: list[str]) -> None:
        args = [*configured_policies, "-p", "automation", "policies", "missing", "review", "absent", "missing"]

        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 1
        assert not result.stderr
        records = cell_payloads(json_lines(result.stdout))
        assert [(row["code"], row["policy"]) for row in records] == [
            ("unknown_policy", "missing"),
            ("unknown_policy", "absent"),
        ]
        assert all("depmesh policies" in str(record["content"]) for record in records)

    @pytest.mark.parametrize("argument", ["2_bad", "--all", "--policy", "--relation"])
    def test_rejects_malformed_names_and_options(self, cli: click.Command, argument: str) -> None:
        result = CliRunner().invoke(cli, ["policies", argument])

        assert result.exit_code == 2
        assert not result.stdout
        assert argument in result.stderr

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_empty_configuration_emits_nothing(self, cli: click.Command, tmp_path: Path, protocol: str) -> None:
        config = tmp_path / "depmesh.toml"
        config.write_text("version = 3\n")

        result = CliRunner().invoke(cli, ["--config", str(config), "-p", protocol, "policies"])

        assert result.exit_code == 0
        assert not result.stdout
        assert not result.stderr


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

    def test_members_help_identifies_the_expression_argument(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["filesets", "members", "--help"])

        assert result.exit_code == 0
        assert "members [OPTIONS] EXPR" in result.stdout
        assert "--fileset EXPR" in result.stdout

    @pytest.mark.parametrize(
        ("arguments", "diagnostic"),
        [
            (["members"], "EXPR"),
            (["members", "one", "two"], "two"),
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

    @pytest.mark.parametrize("expression", ["python", '("python")'])
    def test_members_resolve_properties_for_sorted_distinct_paths_and_skip_unused_commands(
        self, cli: click.Command, tmp_path: Path, expression: str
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

        result = CliRunner().invoke(
            cli, ["--config", str(path), "-p", "automation", "filesets", "members", expression]
        )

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
        path.write_text('version = 3\n[filesets]\n"Tests.v-2" = "@/README.md"\n')

        result = CliRunner().invoke(cli, ["--config", str(path), "-p", protocol, "filesets", "members", "Tests.v-2"])

        assert result.exit_code == 0, result.stderr
        assert "Tests.v-2" in result.stdout
        assert "@/README.md (missing)" in result.stdout
        if protocol == "llm":
            assert "type=fileset_members" in result.stdout.splitlines()

    @pytest.mark.parametrize("protocol", ["human", "llm"])
    def test_members_omit_fileset_name_and_properties_for_a_filtered_reference(
        self, cli: click.Command, tmp_path: Path, protocol: str
    ) -> None:
        write_project(tmp_path)
        args = ["--config", str(tmp_path / "depmesh.toml"), "-p", protocol, "filesets", "members"]

        result = CliRunner().invoke(cli, [*args, 'sources[module="a"]'])

        assert result.exit_code == 0, result.stdout
        assert "- @/src/a.py" in result.stdout.splitlines()
        assert "sources" not in result.stdout
        assert "@/src/b.py" not in result.stdout

    def test_members_preview_anonymous_selection_as_unique_paths_and_states(
        self, cli: click.Command, configured_policies: list[str], tmp_path: Path
    ) -> None:
        args = [*configured_policies, "-p", "automation", "filesets", "members"]
        expression = '(@/src/*.py & sources[module="b"]) | changes | @/src/absent.py'

        result = CliRunner().invoke(cli, [*args, expression])

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        assert not (tmp_path / "cache").exists()
        assert cell_payloads(json_lines(result.stdout)) == [
            {
                "type": "fileset_member",
                "fileset": None,
                "artifact": path,
                "state": state,
                "properties": {},
                "content": None,
            }
            for path, state in [("@/src/absent.py", "missing"), ("@/src/b.py", "present")]
        ]

    @pytest.mark.parametrize("expression", ["empty", "@/src/*.py"])
    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    def test_members_emit_nothing_for_empty_filesets(
        self, cli: click.Command, tmp_path: Path, protocol: str, expression: str
    ) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text('version = 3\n[filesets]\nempty = "[]"\n')

        result = CliRunner().invoke(cli, ["--config", str(path), "-p", protocol, "filesets", "members", expression])

        assert result.exit_code == 0, result.stderr
        assert not result.stdout
        assert not result.stderr

    @pytest.mark.parametrize(
        ("expression", "code"),
        [
            ("Changes", "unknown_fileset_argument"),
            ("changes | Changes", "unknown_fileset_argument"),
            ("changes | )", "invalid_fileset_expression"),
            ('changes | sources[unknown="x"]', "invalid_fileset_expression"),
            ("two words", "invalid_fileset_expression"),
            ("", "invalid_fileset_expression"),
            ("-", "invalid_fileset_expression"),
        ],
    )
    def test_members_reject_invalid_expressions_before_running_sources(
        self, cli: click.Command, configured_policies: list[str], tmp_path: Path, expression: str, code: str
    ) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text(path.read_text().replace("print('src/b.py')", "from pathlib import Path; Path('ran').touch()"))
        args = [*configured_policies, "-p", "automation", "filesets", "members", expression]

        result = CliRunner().invoke(cli, args, input=b"\xff")

        assert result.exit_code == 1
        assert not result.stderr
        assert not (tmp_path / "ran").exists()
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", code)
        assert "filesets members" in str(error["content"])
        if code == "unknown_fileset_argument":
            expected = UnknownFilesetArgument(fileset=FilesetName("Changes"))
            assert error["fileset"] == "Changes"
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
        assert "- python" in lines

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


class TestScanTasks:
    @pytest.mark.parametrize("output", ["unknown", "suspected"])
    def test_output_outside_policy_prevents_fileset_and_cache_access(
        self, cli: click.Command, tmp_path: Path, output: str
    ) -> None:
        write_project(tmp_path)
        path = tmp_path / "depmesh.toml"
        marker = tmp_path / "command-ran"
        command = [sys.executable, "-c", f"from pathlib import Path\nPath({str(marker)!r}).touch()"]
        with path.open("a", encoding="utf-8") as config:
            config.write(f"""
[filesets.probe]
command = {json.dumps(command)}
[policies.audit]
relation = "tests"
{STATUS_LIST}
files = "probe"
match = "source"
[policies.audit.processors.retry]
kind = "command"
command = ["./unused"]
input = ["pending"]
output = ["passed", "{output}"]
""")
        cache = tmp_path / "cache"
        options = ["--config", str(path), "--cache-dir", str(cache), "-p", "automation"]

        result = CliRunner().invoke(cli, [*options, "tasks", "scan", "--all"])

        assert result.exit_code == 2
        (error,) = cell_payloads(json_lines(result.stdout))
        assert error["code"] == "config_validation_failed"
        reason = error["reason"]
        assert isinstance(reason, str)
        assert all(fragment in reason for fragment in ("policies.audit", "retry", output))
        assert not marker.exists()
        assert not cache.exists()

    def test_rescan_reuses_independent_results_for_policies_of_the_same_pair(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        source = ["--source", "@/src/a.py"]
        audit, review = task_payloads(cli, scanned, "query", *source)
        task_payloads(cli, scanned, "mark", "failed", "audit", *source, "--report", "Missing test.")
        task_payloads(cli, scanned, "mark", "passed", "review", *source, "--report", "Reviewed.")

        (scan,) = task_payloads(cli, scanned, "scan", "--all")

        assert scan["tasks_created"] == 0
        assert task_payloads(cli, scanned, "query", *source, "--order-by", "policy") == [
            {**audit, "status": "failed", "report": "Missing test."},
            {**review, "status": "passed", "report": "Reviewed."},
        ]

    def test_group_help_lists_scan(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["tasks", "--help"])

        assert result.exit_code == 0
        assert "scan" in result.stdout.partition("Commands")[2].split()

    @pytest.mark.parametrize("arguments", [[], ["audit", "--all"]])
    def test_requires_names_or_all_before_scanning(
        self, cli: click.Command, configured_policies: list[str], tmp_path: Path, arguments: list[str]
    ) -> None:
        result = CliRunner().invoke(cli, [*configured_policies, "-p", "automation", "tasks", "scan", *arguments])

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert error["code"] == "invalid_arguments"
        assert "--all" in str(error["content"])
        assert not (tmp_path / "cache").exists()

    @pytest.mark.parametrize(
        "arguments",
        [
            ["2_bad"],
            ["--task", "T-1-b"],
            ["--frontier"],
            ["--allow-late"],
            ["--fields", "policy"],
            ["--order-by", "target"],
            ["--obsolete"],
            ["--older-than", "1d"],
            ["--fileset", "changes"],
            ["--match", "both"],
            ["--check", "both"],
            ["@/src/a.py"],
        ],
    )
    def test_rejects_unsupported_options_and_malformed_policy_names(
        self, cli: click.Command, arguments: list[str]
    ) -> None:
        result = CliRunner().invoke(cli, ["tasks", "scan", *arguments])

        assert result.exit_code == 2
        assert not result.stdout
        assert arguments[0] in result.stderr

    @pytest.mark.parametrize("protocol", ["human", "llm"])
    def test_all_queues_separate_tasks_per_policy_for_shared_pairs(
        self, cli: click.Command, tmp_path: Path, protocol: str
    ) -> None:
        write_project(tmp_path)
        path = tmp_path / "depmesh.toml"
        with path.open("a", encoding="utf-8") as config:
            config.write(f'\n[policies.review]\nrelation = "tested_by"\n{POLICY_STATUSES}\n')
            config.write(f'[policies.audit]\nrelation = "tests"\n{POLICY_STATUSES}\n')
        cache = tmp_path / "cache"

        result = CliRunner().invoke(
            cli,
            ["--config", str(path), "--cache-dir", str(cache), "-p", protocol, "tasks", "scan", "--all"],
        )

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        assert cache.is_dir()
        lines = [line.split() for line in result.stdout.splitlines()]
        assert ["review", "2", "pending=2"] in lines
        assert ["audit", "2", "pending=2"] in lines
        assert ["Total", "4", "pending=4"] in lines
        assert ["Files", "examined", "4"] in lines
        assert ["Tasks", "created", "4"] in lines
        assert ["Tasks", "removed", "0"] in lines
        if protocol == "llm":
            assert "type=task_scan" in result.stdout.splitlines()

    def test_scans_all_pairs_and_uses_configured_filesets_only_for_selected_policies(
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
[policies.reverse]
relation = "tested_by"
{POLICY_STATUSES}
files = "changes"
match = "target"
[policies.coverage]
relation = "tests"
{POLICY_STATUSES}
files = "changes"
match = "source"
[policies.links]
relation = "links"
{POLICY_STATUSES}
files = "changes"
[policies.excluded]
relation = "other"
{POLICY_STATUSES}
files = "unused"
[policies.unnamed]
relation = "tests"
{POLICY_STATUSES}
files = "unused"
""")
        options = ["--config", str(path), "--cache-dir", str(tmp_path / "cache"), "-p", "automation"]
        result = CliRunner().invoke(cli, [*options, "tasks", "scan", "links", "coverage", "reverse", "links"])

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        assert (tmp_path / "ran").exists()
        assert cell_payloads(json_lines(result.stdout)) == [
            {
                "type": "task_scan",
                "policies": [
                    {"policy": "reverse", "tasks": 2, "statuses": {"pending": 2}},
                    {"policy": "coverage", "tasks": 2, "statuses": {"pending": 2}},
                    {"policy": "links", "tasks": 4, "statuses": {"pending": 4}},
                ],
                "tasks": 8,
                "statuses": {"pending": 8},
                "files_examined": 4,
                "tasks_created": 8,
                "tasks_removed": 0,
                "content": None,
            }
        ]

    def test_shares_a_command_across_a_composed_fileset_and_relation_for_a_deleted_source(
        self, cli: click.Command, tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        script = "from pathlib import Path\nPath('ran').touch(exist_ok=False)\nprint('src/gone.py')"
        path.write_text(f"""version = 3
{STATUS_TABLE}
[filesets]
changes = {{ command = {json.dumps([sys.executable, "-c", script])} }}
python = "@/src/*.py"
changed_python = "python & changes"
readme = "@/README.md"

[relations.docs]
reverse_id = "documents"
rules = ["changed_python => readme"]

[policies.review]
relation = "docs"
{POLICY_STATUSES}
files = "changed_python"
match = "source"
""")
        touch(tmp_path / "README.md")
        options = ["--config", str(path), "--cache-dir", str(tmp_path / "cache")]

        (scan,) = task_payloads(cli, options, "scan", "--all")

        assert scan["tasks_created"] == 1
        (row,) = task_payloads(cli, options, "query")
        assert (row["source"], row["source_state"], row["target"]) == ("@/src/gone.py", "missing", "@/README.md")

    def test_overlapping_scans_reuse_only_the_selected_cache(self, cli: click.Command, tmp_path: Path) -> None:
        project = tmp_path / "project"
        write_project(project)
        path = project / "depmesh.toml"
        with path.open("a", encoding="utf-8") as config:
            config.write(f"""
[filesets.changes]
command = {json.dumps([sys.executable, "-c", "print('src/b.py')"])}
[policies.audit]
relation = "tested_by"
{POLICY_STATUSES}
files = "changes"
match = "source"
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
            result = CliRunner().invoke(cli, [*options, "tasks", "scan", "--all"])

            assert result.exit_code == 0, result.stdout
            (summary,) = cell_payloads(json_lines(result.stdout))
            assert summary["policies"] == [{"policy": "audit", "tasks": 2, "statuses": {"pending": 2}}]
            assert summary["files_examined"] == 4
            assert summary["tasks_created"] == created
            assert summary["tasks_removed"] == 0

    def test_scan_invalidates_tasks_across_policies_but_replaces_them_only_for_the_selected_policy(
        self, cli: click.Command, tmp_path: Path
    ) -> None:
        write_project(tmp_path)
        path = tmp_path / "depmesh.toml"
        with path.open("a", encoding="utf-8") as config:
            config.write(f"""
[filesets.changes]
command = {json.dumps([sys.executable, "-c", "print('src/a.py')"])}
[policies.review]
relation = "tests"
{POLICY_STATUSES}
files = "changes"
match = "target"
[policies.audit]
relation = "tested_by"
{POLICY_STATUSES}
""")
        options = ["--config", str(path), "--cache-dir", str(tmp_path / "cache"), "-p", "automation"]
        args = [*options, "tasks", "scan"]
        initial = CliRunner().invoke(cli, [*args, "--all"])
        assert initial.exit_code == 0, initial.stdout
        assert json.loads(initial.stdout)["tasks_created"] == 4
        (tmp_path / "src/a.py").write_text("changed")

        result = CliRunner().invoke(cli, [*args, "review"])

        assert result.exit_code == 0, result.stdout
        (summary,) = cell_payloads(json_lines(result.stdout))
        assert summary["policies"] == [{"policy": "review", "tasks": 2, "statuses": {"pending": 2}}]
        assert summary["files_examined"] == 4
        assert summary["tasks_created"] == 1
        assert summary["tasks_removed"] == 0
        pending = task_payloads(cli, options, "query", "--obsolete", "--status", "pending")
        assert [(row["policy"], row["source"]) for row in pending] == [
            ("review", "@/src/a.py"),
            ("audit", "@/src/a.py"),
        ]
        restored = CliRunner().invoke(cli, [*args, "--all"])
        assert restored.exit_code == 0, restored.stdout
        assert json.loads(restored.stdout)["tasks_created"] == 1

    def test_cache_error_suppresses_summary_and_preserves_unrelated_data(
        self, cli: click.Command, tmp_path: Path
    ) -> None:
        write_project(tmp_path)
        path = tmp_path / "depmesh.toml"
        with path.open("a", encoding="utf-8") as config:
            config.write(f'\n[policies.audit]\nrelation = "tests"\n{POLICY_STATUSES}\n')
        cache = tmp_path / "cache"
        cache.write_text("unrelated")
        options = ["--config", str(path), "--cache-dir", str(cache), "-p", "automation"]

        result = CliRunner().invoke(cli, [*options, "tasks", "scan", "--all"])

        assert result.exit_code == 3
        (error,) = cell_payloads(json_lines(result.stdout))
        assert error["type"] == "error"
        assert error["code"] == "cache_access_failed"
        assert error["path"] == str(cache)
        assert cache.read_text() == "unrelated"

    def test_all_reports_zero_totals_without_configured_policies(self, cli: click.Command, tmp_path: Path) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text("version = 3\n")
        cache = tmp_path / "cache"

        options = ["--config", str(path), "--cache-dir", str(cache), "-p", "automation"]
        result = CliRunner().invoke(cli, [*options, "tasks", "scan", "--all"])

        assert result.exit_code == 0, result.stdout
        assert not cache.exists()
        assert cell_payloads(json_lines(result.stdout)) == [
            {
                "type": "task_scan",
                "policies": [],
                "tasks": 0,
                "statuses": {},
                "files_examined": 0,
                "tasks_created": 0,
                "tasks_removed": 0,
                "content": None,
            }
        ]

    def test_reports_each_unknown_policy_once_in_request_order_before_scanning(
        self, cli: click.Command, tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text(
            f'version = 3\n{STATUS_TABLE}\n[relations.tests]\nreverse_id = "tested_by"\n'
            f'[policies.audit]\nrelation = "tests"\n{POLICY_STATUSES}\n'
        )
        policies = ["unknown", "audit", "missing", "unknown"]
        cache = tmp_path / "cache"
        options = ["--config", str(path), "--cache-dir", str(cache), "-p", "automation"]

        result = CliRunner().invoke(cli, [*options, "tasks", "scan", *policies])

        assert result.exit_code == 1
        assert not cache.exists()
        assert not result.stderr
        errors: EnvironmentErrors = [
            UnknownPolicy(policy=PolicyName("unknown")),
            UnknownPolicy(policy=PolicyName("missing")),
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
            f"version = 3\n{STATUS_TABLE}\n[filesets.changes]\ncommand = {json.dumps(command)}\n"
            f'[relations.tests]\nreverse_id = "tested_by"\n[policies.audit]\nrelation = "tests"\n{POLICY_STATUSES}\n'
            'files = "changes"\n'
        )

        cache = tmp_path / "cache"
        options = ["--config", str(path), "--cache-dir", str(cache), "-p", "automation"]
        result = CliRunner().invoke(cli, [*options, "tasks", "scan", "--all"])

        assert result.exit_code == 3
        assert not cache.exists()
        assert not result.stderr
        (record,) = cell_payloads(json_lines(result.stdout))
        assert record["type"] == "error"
        assert record["code"] == FilesetCommandFailed(returncode=7, stderr="").code
        assert record["returncode"] == 7
        assert "Scope: fileset `changes`" in str(record["content"])


@pytest.fixture
def configured_policies(tmp_path: Path) -> list[str]:
    write_project(tmp_path)
    path = tmp_path / "depmesh.toml"
    with path.open("a", encoding="utf-8") as config:
        config.write(f"""
[filesets.changes]
command = {json.dumps([sys.executable, "-c", "print('src/b.py')"])}
[relations.links]
reverse_id = "linked_by"
[policies.audit]
relation = "tested_by"
description = "Check coverage."
{POLICY_STATUSES}
match = "source"
[policies.review]
relation = "tests"
{POLICY_STATUSES}
""")
    return ["--config", str(path), "--cache-dir", str(tmp_path / "cache")]


@pytest.fixture
def scanned(cli: click.Command, configured_policies: list[str]) -> list[str]:
    task_payloads(cli, configured_policies, "scan", "--all")
    return configured_policies


def task_payloads(
    cli: click.Command, options: list[str], *arguments: str, stdin: bytes | None = None
) -> list[dict[str, object]]:
    args = [*options, "-p", "automation", "tasks", *arguments]
    result = CliRunner().invoke(cli, args, input=stdin)
    assert result.exit_code == 0, (result.exception, result.stdout, result.stderr)
    assert not result.stderr
    if arguments[0] == "process":
        return processing_payloads(result.stdout)
    return cell_payloads(json_lines(result.stdout))


@pytest.fixture
def dependent_policies(tmp_path: Path, scanned: list[str]) -> list[str]:
    path = tmp_path / "depmesh.toml"
    path.write_text(path.read_text().replace("[policies.audit]", '[policies.audit]\nprerequisites = ["review"]'))
    return scanned


def advance_two_days(mocker: MockerFixture) -> None:
    mocker.patch.object(time, "time_ns", return_value=time.time_ns() + 2 * 86_400 * 1_000_000_000)


@pytest.fixture
def aged_results(cli: click.Command, scanned: list[str], mocker: MockerFixture) -> list[str]:
    """Both policies failed for a.py two days ago. Both b.py tasks are still pending."""
    task_payloads(cli, scanned, "mark", "failed", "--all", "--source", "@/src/a.py", "--report", "initial")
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


class TestSingleOption:
    @pytest.mark.parametrize(("values", "expected"), [(None, None), ([], None), ([3], 3)])
    def test_returns_the_optional_value(self, values: list[int] | None, expected: int | None) -> None:
        assert _single_option("--limit", values).unwrap() == expected

    @pytest.mark.parametrize("values", [[1, 1], [1, 2]])
    def test_rejects_repeated_values(self, values: list[int]) -> None:
        result = _single_option("--limit", values)

        assert result.is_err(cli_errors.InvalidArguments)

    @pytest.mark.parametrize(
        ("command", "repeated_option"),
        [
            (["process", "--scan"], ("--jobs", "2", "2")),
            (["process", "--scan"], ("--max-dispatches", "1", "3")),
            (["process", "--scan"], ("--soft-stop-after", "5m", "5m")),
            (["query"], ("--limit", "2", "2")),
            (["query"], ("--older-than", "1h", "2h")),
            (["summary"], ("--older-than", "1d", "1d")),
            (["mark", "passed"], ("--older-than", "1d", "2d")),
            (["delete"], ("--older-than", "2w", "2w")),
        ],
    )
    def test_repeats_fail_before_reading_input_or_opening_the_cache(
        self,
        cli: click.Command,
        configured_policies: list[str],
        tmp_path: Path,
        command: list[str],
        repeated_option: tuple[str, str, str],
    ) -> None:
        option, first, second = repeated_option
        args = [*configured_policies, "-p", "automation", "tasks", *command, "audit", "--fileset", "-"]

        result = CliRunner().invoke(cli, [*args, option, first, option, second], input=b"\xff")

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert error["code"] == "invalid_arguments"
        assert option in str(error["content"])
        assert not (tmp_path / "cache").exists()


class TestValidateUpdateScope:
    @pytest.mark.parametrize(
        ("policies", "task_ids", "all_policies"),
        [
            ([PolicyName("audit")], None, False),
            (None, [TaskId(1)], False),
            ([PolicyName("audit")], [TaskId(1)], False),
            (None, None, True),
        ],
    )
    def test_accepts_an_explicit_scope(
        self, policies: list[PolicyName] | None, task_ids: list[TaskId] | None, all_policies: bool
    ) -> None:
        _validate_update_scope(policies=policies, task_ids=task_ids, all_policies=all_policies).unwrap()

    @pytest.mark.parametrize(
        ("policies", "task_ids", "all_policies"),
        [(None, None, False), ([PolicyName("audit")], None, True), (None, [TaskId(1)], True)],
    )
    def test_rejects_missing_or_conflicting_scopes(
        self, policies: list[PolicyName] | None, task_ids: list[TaskId] | None, all_policies: bool
    ) -> None:
        result = _validate_update_scope(policies=policies, task_ids=task_ids, all_policies=all_policies)

        assert result.is_err(cli_errors.InvalidArguments)

    @pytest.mark.parametrize("command", [["mark", "passed"], ["delete"]])
    @pytest.mark.parametrize(
        "arguments",
        [
            [],
            ["--source", "@/src/a.py"],
            ["--target", "@/tests/test_a.py"],
            ["--status", "pending"],
            ["--older-than", "1d"],
            ["--fileset", "changes"],
            ["--fileset", "-", "--match", "source"],
            ["audit", "--all", "--fileset", "-"],
            ["--task", "T-1-b", "--all", "--fileset", "-"],
        ],
    )
    def test_requires_an_explicit_scope_before_reading_input_or_writing_tasks(
        self, cli: click.Command, scanned: list[str], command: list[str], arguments: list[str]
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        args = [*scanned, "-p", "automation", "tasks", *command, *arguments]

        result = CliRunner().invoke(cli, args, input=b"\xff")

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert error["code"] == "invalid_arguments"
        assert "--all" in str(error["content"])
        assert "--task" in str(error["content"])
        assert task_payloads(cli, scanned, "query") == before


class TestTaskFilters:
    def test_omitted_options_produce_unrestricted_filters(self, tmp_path: Path) -> None:
        project = ProjectConfig(config_path=ProjectConfigPath(tmp_path / "depmesh.toml"))
        with project_config.scope(project):
            filters = _task_filters(PathInput(tmp_path), None, None, None, None, None)

        assert filters.unwrap() == TaskFilters()

    @pytest.mark.parametrize("endpoint", ["--source", "--target"])
    @pytest.mark.parametrize(
        "command",
        [
            ["summary", "--fileset", "-"],
            ["query", "--fileset", "-"],
            ["mark", "passed", "--fileset", "-"],
            ["mark", "passed", "--report", "-"],
            ["delete", "--fileset", "-"],
        ],
    )
    def test_invalid_endpoint_precedes_stdin_and_leaves_tasks_intact(
        self, cli: click.Command, scanned: list[str], command: list[str], endpoint: str
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        args = [
            *scanned,
            "-p",
            "automation",
            "tasks",
            *command,
            "audit",
            endpoint,
            "@/src/a.py",
            endpoint,
            "@/../outside",
        ]

        result = CliRunner().invoke(cli, args, input=b"\xff")

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "invalid_arguments")
        assert error["reason"] == InvalidProjectPath(path="@/../outside").format_message()
        assert task_payloads(cli, scanned, "query") == before


class TestTaskSelection:
    @pytest.mark.parametrize(
        "command",
        [
            ["summary", "--fileset", "-"],
            ["query", "--fileset", "-"],
            ["mark", "passed", "--fileset", "-"],
            ["mark", "passed", "--report", "-"],
            ["delete", "--fileset", "-"],
        ],
    )
    def test_unknown_policy_rejects_the_entire_selection_before_reading_input(
        self, cli: click.Command, scanned: list[str], command: list[str]
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        args = [*scanned, "-p", "automation", "tasks", *command, "audit", "unknown"]

        result = CliRunner().invoke(cli, args, input=b"\xff")

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["code"], error["policy"]) == ("unknown_policy", "unknown")
        assert "depmesh policies" in str(error["content"])
        assert task_payloads(cli, scanned, "query") == before

    @pytest.mark.parametrize(
        "command",
        [["process", "audit"], ["summary"], ["query"], ["query", "--fileset", "-"], ["mark", "passed"], ["delete"]],
    )
    def test_task_commands_reject_positional_paths(
        self, cli: click.Command, scanned: list[str], command: list[str]
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        args = [*scanned, "-p", "automation", "tasks", *command, "@/src/a.py"]

        result = CliRunner().invoke(cli, args, input=b"\xff")

        assert result.exit_code == 2
        assert not result.stdout
        assert "@/src/a.py" in result.stderr
        assert task_payloads(cli, scanned, "query") == before

    @pytest.mark.parametrize(
        ("command", "expression"),
        [
            (["process", "--scan", "audit"], "sources | )"),
            (["query"], "two words"),
            (["summary"], '*[module="a"]'),
            (["mark", "passed", "--all"], "sources |"),
            (["delete", "--all"], ""),
        ],
    )
    def test_invalid_expression_fails_before_scanning_or_changing_tasks(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, command: list[str], expression: str
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        (tmp_path / "src/b.py").write_text("changed since scan")
        args = [*scanned, "-p", "automation", "tasks", *command, "--fileset", expression]

        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "invalid_fileset_expression")
        assert "--fileset" in str(error["content"])
        assert task_payloads(cli, scanned, "query") == before

    def test_task_commands_ignore_configured_processing_files_without_a_direct_filter(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        config = path.read_text().replace("[policies.audit]", '[policies.audit]\nfiles = "changes"')
        path.write_text(config.replace("print('src/b.py')", "raise SystemExit(7)"))

        (marked,) = task_payloads(cli, scanned, "mark", "passed", "--all")

        assert marked["tasks_changed"] == 4
        assert len(task_payloads(cli, scanned, "query", "--status", "passed")) == 4
        (summary,) = task_payloads(cli, scanned, "summary")
        assert summary["statuses"] == {"passed": 4}
        (deleted,) = task_payloads(cli, scanned, "delete", "--all")
        assert deleted["tasks_removed"] == 4

    def test_omitting_inputs_leaves_the_selection_unspecified(self) -> None:
        selection = _task_selection(policies=None, fileset=None, match=None)

        assert selection.unwrap() is None

    @pytest.mark.parametrize("match", [None, EndpointMatch.target])
    def test_keeps_the_requested_fileset_and_optional_match_mode_for_resolution(
        self, match: EndpointMatch | None
    ) -> None:
        fileset = FilesetExpression("changes & sources")
        selection = _task_selection(policies=None, fileset=[fileset], match=None if match is None else [match])

        assert selection.unwrap() == TaskSelection(files=fileset, match=match)

    def test_match_requires_a_direct_selection(self) -> None:
        selection = _task_selection(policies=None, fileset=None, match=[EndpointMatch.both])

        assert selection.is_err(cli_errors.InvalidArguments)

    def test_conflict_precedes_reading_stdin(self, mocker: MockerFixture) -> None:
        stdin = mocker.patch.object(sys, "stdin")

        result = _task_selection(policies=None, fileset=["changes", "-"], match=[EndpointMatch.source])

        assert result.is_err(cli_errors.InvalidArguments)
        stdin.buffer.read.assert_not_called()


@pytest.fixture
def action_policies(tmp_path: Path, scanned: list[str]) -> list[str]:
    path = tmp_path / "depmesh.toml"
    custom = """statuses = ["pending", "suspected", "passed", "failed"]
processors.start.kind = "constant"
processors.start.input = ["pending"]
processors.start.output = ["suspected"]
processors.review.kind = "action_request"
processors.review.input = ["suspected"]
processors.review.output = ["passed", "pending"]
processors.review.text = "Review {status} for {source} and {target}. Evidence [{report}]"
"""
    path.write_text(path.read_text().replace(POLICY_STATUSES, custom, 1))
    return scanned


def configure_failing_journal(tmp_path: Path) -> None:
    command = [sys.executable, "-c", "raise SystemExit(7)", "$content"]
    with (tmp_path / "depmesh.toml").open("a", encoding="utf-8") as config:
        config.write(f"\n[journal]\ncmd = {json.dumps(command)}\n")


class TestProcessTasks:
    @pytest.fixture
    def automatic_config(self, tmp_path: Path, configured_policies: list[str]) -> list[str]:
        path = tmp_path / "depmesh.toml"
        custom = """statuses = ["pending", "suspected", "passed"]
processors.start = { kind = "constant", input = ["pending"], output = ["suspected"], batch_by = "frontier" }
processors.finish = { kind = "constant", input = ["suspected"], output = ["passed"], batch_by = "frontier" }"""
        path.write_text(path.read_text().replace(POLICY_STATUSES, custom, 1))
        return configured_policies

    @pytest.fixture
    def automatic(self, cli: click.Command, automatic_config: list[str]) -> list[str]:
        task_payloads(cli, automatic_config, "scan", "--all")
        return automatic_config

    @pytest.mark.parametrize("fail_on_progress", [False, True])
    def test_journal_command_receives_only_progress_before_ordinary_results(
        self, cli: click.Command, tmp_path: Path, automatic_config: list[str], fail_on_progress: bool
    ) -> None:
        log = tmp_path / "events.jsonl"
        script = (
            "import json, sys\n"
            "with open(sys.argv[1], 'a', encoding='utf-8') as output:\n"
            "    print(json.dumps(sys.argv[2:]), file=output)"
        )
        if fail_on_progress:
            script += "\nif sys.argv[3].startswith('Progress'):\n    raise SystemExit(7)"
        command = [sys.executable, "-c", script, str(log), "$actor_id", "$content"]
        with (tmp_path / "depmesh.toml").open("a", encoding="utf-8") as config:
            config.write(f"\n[journal]\ncmd = {json.dumps(command)}\n")
        (scan,) = task_payloads(cli, automatic_config, "scan", "audit")
        assert scan["tasks_created"] == 2
        assert not log.exists()

        args = [*automatic_config, "-p", "automation", "tasks", "process", "audit"]
        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        cells = cell_payloads(json_lines(result.stdout))
        if fail_on_progress:
            warning = cells.pop()
            assert warning["type"] == "warning"
            assert "exit code 7" in str(warning["message"])
        *events, counts, summary = cells
        assert (counts["type"], summary["type"]) == ("task_process", "task_summary")
        assert summary["statuses"] == {"passed": 2}
        for event in events:
            assert set(event) == {"type", "timestamp", "actor_id", "content"}
            assert event["type"] == "journal"
            assert event["actor_id"] == "depmesh"
            assert datetime.fromisoformat(str(event["timestamp"])).tzinfo is not None
        messages = [str(event["content"]) for event in events]
        assert messages == [
            "Processing audit (jobs=1, scan=False)",
            "Selection (selected=2, unresolved=2, frontier=2)",
            "Started audit.start (constant)",
            "Progress (completed_batches=1, active_batches=0, unresolved=2)",
            "Started audit.finish (constant)",
            "Processing finished (tasks_processed=2, dispatches=4, batches=2, frontier=0, unresolved=0)",
        ]
        forwarded = messages[:4] if fail_on_progress else messages
        assert [json.loads(line) for line in log.read_text().splitlines()] == [
            ["depmesh", message] for message in forwarded
        ]
        assert [row["status"] for row in task_payloads(cli, automatic_config, "query", "audit")] == [
            "passed",
            "passed",
        ]

    @pytest.mark.parametrize(
        ("limit", "reason"),
        [(["--max-dispatches", "2"], "dispatch limit"), (["--soft-stop-after", "1s"], "soft stop")],
    )
    def test_processing_pause_reports_the_limit_and_remaining_frontier_once(
        self, cli: click.Command, automatic: list[str], mocker: MockerFixture, limit: list[str], reason: str
    ) -> None:
        clock = mocker.patch("depmesh.processing.application.monotonic", return_value=0.0)
        emit = StreamOutputEmitter.journal

        def advance_clock(emitter: StreamOutputEmitter, content: str, *, actor_id: str) -> None:
            if content.startswith("Started "):
                clock.return_value = 2.0
            emit(emitter, content, actor_id=actor_id)

        mocker.patch.object(StreamOutputEmitter, "journal", autospec=True, side_effect=advance_clock)
        args = [*automatic, "-p", "automation", "tasks", "process", "audit", *limit]

        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 0, result.stdout
        *events, counts, summary = cell_payloads(json_lines(result.stdout))
        assert (counts["frontier_size"], summary["statuses"]) == (2, {"suspected": 2})
        messages = [str(event["content"]) for event in events]
        assert not any(message.startswith("Progress") for message in messages)
        assert [message for message in messages if message.startswith("Processing paused")] == [
            f"Processing paused at the {reason} "
            "(tasks_processed=2, dispatches=2, batches=1, frontier=2, unresolved=2)"
        ]

    def test_group_help_lists_process(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["tasks", "--help"])

        assert result.exit_code == 0
        assert "process" in result.stdout.partition("Commands")[2].split()

    @pytest.mark.parametrize(
        ("arguments", "diagnostic"),
        [
            ([], "POLICY"),
            (["--scan", "--fileset", "-"], "POLICY"),
            (["--policy", "audit", "--scan"], "--policy"),
            (["--all"], "--all"),
            (["--scan", "--fileset", "-", "audit", "bad-name"], "bad-name"),
        ],
    )
    def test_requires_positional_policy_names_before_reading_input(
        self, cli: click.Command, automatic_config: list[str], tmp_path: Path, arguments: list[str], diagnostic: str
    ) -> None:
        args = [*automatic_config, "-p", "automation", "tasks", "process", *arguments]

        result = CliRunner().invoke(cli, args, input=b"\xff")

        assert result.exit_code == 2
        assert not result.stdout
        assert diagnostic in result.stderr
        assert not (tmp_path / "cache").exists()

    @pytest.mark.parametrize("fileset", ["-", "changes"])
    def test_unknown_policy_stops_the_whole_selection_before_reading_files_or_scanning(
        self, cli: click.Command, automatic_config: list[str], tmp_path: Path, fileset: str
    ) -> None:
        path = tmp_path / "depmesh.toml"
        script = "from pathlib import Path; Path('ran').touch(); print('src/b.py')"
        path.write_text(path.read_text().replace("print('src/b.py')", script))
        args = [*automatic_config, "-p", "automation", "tasks", "process", "--scan", "--fileset", fileset]

        result = CliRunner().invoke(cli, [*args, "audit", "absent"], input=b"\xff")

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        expected = UnknownPolicy(policy=PolicyName("absent"))
        assert (error["type"], error["code"], error["policy"]) == ("error", expected.code, expected.policy)
        assert expected.format_message() in str(error["content"])
        assert not (tmp_path / "ran").exists()
        assert not (tmp_path / "cache").exists()

    @pytest.mark.parametrize(
        "arguments",
        [
            ["--at-most", "1"],
            ["--match", "both"],
            ["--match", "source", "--fileset", "@/src/a.py"],
            ["--relation", "tests", "--scan"],
            ["-r", "tested_by", "--scan"],
            ["--max-dispatches", "-1"],
            ["--max-dispatches", "0"],
            ["--max-dispatches", "1.5"],
            ["--soft-stop-after", "0s"],
            ["--soft-stop-after", "-1s"],
            ["--soft-stop-after", "1"],
            ["--soft-stop-after", "1ns"],
            ["--launch-window", "1m"],
            ["--frontier"],
            ["--stop-on", "passed"],
            ["--jobs", "0"],
            ["--jobs", "-1"],
            ["--jobs", "1.5"],
            ["--status", "pending"],
            ["--task", "T-1-b"],
            ["--obsolete"],
            ["--show-tasks"],
        ],
    )
    def test_rejects_malformed_bounds_and_unsupported_options(self, cli: click.Command, arguments: list[str]) -> None:
        result = CliRunner().invoke(cli, ["-p", "automation", "tasks", "process", "audit", *arguments])

        assert result.exit_code == 2
        assert not result.stdout
        assert arguments[0] in result.stderr

    def test_rejects_conflicting_selections_before_reading_stdin_or_writing_tasks(
        self, cli: click.Command, automatic: list[str]
    ) -> None:
        before = task_payloads(cli, automatic, "query")
        args = [*automatic, "-p", "automation", "tasks", "process", "audit", "--fileset", "changes", "--fileset", "-"]
        result = CliRunner().invoke(cli, args, input=b"\xff")

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "invalid_arguments")
        assert task_payloads(cli, automatic, "query") == before

    def test_dispatch_budget_splits_second_batch_and_next_invocation_resumes(
        self, cli: click.Command, automatic: list[str], tmp_path: Path
    ) -> None:
        args = ["audit"]
        first, second = task_payloads(cli, automatic, "query", *args)
        (tmp_path / "src/b.py").write_text("changed since scan")

        limited = task_payloads(cli, automatic, "process", "audit", "--max-dispatches", "3")

        assert limited == [
            {
                "type": "task_process",
                "frontier_size": 1,
                "tasks_processed": 2,
                "dispatches": 3,
                "batches": 2,
                "content": None,
            },
            {
                "type": "task_summary",
                "policies": [{"policy": "audit", "tasks": 2, "statuses": {"suspected": 1, "passed": 1}}],
                "tasks": 2,
                "statuses": {"suspected": 1, "passed": 1},
                "content": None,
            },
        ]
        assert task_payloads(cli, automatic, "query", *args, "--order-by", "task_id") == [
            {**first, "status": "passed"},
            {**second, "status": "suspected"},
        ]
        resumed, summary = task_payloads(cli, automatic, "process", "audit")
        assert resumed["frontier_size"] == 0
        assert (resumed["tasks_processed"], resumed["dispatches"], resumed["batches"]) == (1, 1, 1)
        assert summary["statuses"] == {"passed": 2}
        assert task_payloads(cli, automatic, "query", *args) == [
            {**row, "status": "passed"} for row in (first, second)
        ]
        assert task_payloads(cli, automatic, "query", "--obsolete") == []

    def test_processing_an_empty_cache_does_not_scan(self, cli: click.Command, automatic_config: list[str]) -> None:
        result, summary = task_payloads(cli, automatic_config, "process", "audit", "review")

        assert result["frontier_size"] == 0
        assert (result["tasks_processed"], result["dispatches"], result["batches"]) == (0, 0, 0)
        assert summary["type"] == "task_summary"
        assert summary["policies"] == [
            {"policy": "audit", "tasks": 0, "statuses": {}},
            {"policy": "review", "tasks": 0, "statuses": {}},
        ]
        assert task_payloads(cli, automatic_config, "query") == []

    @staticmethod
    @pytest.mark.parametrize(
        ("selection", "indices"),
        [
            ([], [1]),
            (["--fileset", "tests"], []),
            (["--fileset", "sources"], [0, 1]),
            (["--fileset", "-"], [0]),
            (["--fileset", "@/src/a.py"], [0]),
            (["--fileset", "@/src/*.py - changes"], [0]),
        ],
    )
    def test_default_processing_advances_only_the_selected_tasks(
        cli: click.Command, automatic: list[str], tmp_path: Path, selection: list[str], indices: list[int]
    ) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text(path.read_text().replace("[policies.audit]", '[policies.audit]\nfiles = "changes"'))
        before = task_payloads(cli, automatic, "query")
        args = ["process", "audit", *selection]
        result, summary = task_payloads(cli, automatic, *args, stdin=b"src/a.py\n")

        assert result["frontier_size"] == 0
        assert result["tasks_processed"] == len(indices)
        assert summary["tasks"] == len(indices)
        assert summary["statuses"] == ({"passed": len(indices)} if indices else {})
        assert task_payloads(cli, automatic, "query", "--order-by", "task_id") == [
            {**row, "status": "passed"} if i in indices else row for i, row in enumerate(before)
        ]

    @staticmethod
    @pytest.mark.parametrize(
        ("selection", "uses_command"),
        [
            ([], True),
            (["--fileset", "changes"], True),
            (["--fileset", "@/src/b.py"], False),
            (["--fileset", "changes & sources"], True),
            (["--fileset", "-"], False),
        ],
    )
    def test_scan_discovers_missing_files_and_keeps_unselected_tasks_pending(
        cli: click.Command, automatic_config: list[str], tmp_path: Path, selection: list[str], uses_command: bool
    ) -> None:
        path = tmp_path / "depmesh.toml"
        configured = "unused" if selection else "changes"
        config = path.read_text().replace("[policies.audit]", f'[policies.audit]\nfiles = "{configured}"')
        config = config.replace(
            "print('src/b.py')", "from pathlib import Path; Path('ran').touch(exist_ok=False); print('src/b.py')"
        )
        path.write_text(config + '\n[filesets.unused]\ncommand = ["./unused"]\n')
        (tmp_path / "src/b.py").unlink()
        args = ["process", "--scan", "audit", *selection]

        result, summary = task_payloads(cli, automatic_config, *args, stdin=b"src/b.py\n")

        assert (result["type"], result["frontier_size"], result["tasks_processed"]) == ("task_process", 0, 1)
        assert summary["type"] == "task_summary"
        assert summary["policies"] == [{"policy": "audit", "tasks": 1, "statuses": {"passed": 1}}]
        rows = task_payloads(cli, automatic_config, "query", "--order-by", "source")
        assert [(row["policy"], row["source"], row["source_state"], row["status"]) for row in rows] == [
            ("audit", "@/src/a.py", "present", "pending"),
            ("audit", "@/src/b.py", "missing", "passed"),
        ]
        assert (tmp_path / "ran").exists() is uses_command

    def test_scan_with_an_empty_selection_still_includes_all_pairs(
        self, cli: click.Command, automatic_config: list[str]
    ) -> None:
        result, summary = task_payloads(
            cli, automatic_config, "process", "--scan", "--fileset", "-", "audit", "review", stdin=b""
        )

        assert (result["frontier_size"], result["tasks_processed"]) == (0, 0)
        assert summary["policies"] == [
            {"policy": "audit", "tasks": 0, "statuses": {}},
            {"policy": "review", "tasks": 0, "statuses": {}},
        ]
        rows = task_payloads(cli, automatic_config, "query")
        assert [(row["policy"], row["source"], row["status"]) for row in rows] == [
            ("audit", "@/src/a.py", "pending"),
            ("audit", "@/src/b.py", "pending"),
            ("review", "@/src/a.py", "pending"),
            ("review", "@/src/b.py", "pending"),
        ]

    def test_direct_files_use_the_matching_mode_of_each_policy(self, cli: click.Command, scanned: list[str]) -> None:
        result, summary, request = task_payloads(
            cli, scanned, "process", "--fileset", "@/tests/test_b.py", "audit", "review"
        )

        assert result["frontier_size"] == 1
        assert summary["policies"] == [
            {"policy": "audit", "tasks": 0, "statuses": {}},
            {"policy": "review", "tasks": 1, "statuses": {"pending": 1}},
        ]
        assert "@/tests/test_b.py" in str(request["content"])

    @pytest.mark.parametrize("protocol", ["human", "llm"])
    def test_text_follows_the_counts_with_a_summary_of_selected_tasks(
        self, cli: click.Command, automatic: list[str], protocol: str
    ) -> None:
        args = [*automatic, "-p", protocol, "tasks", "process", "audit"]

        result = CliRunner().invoke(cli, [*args, "--scan", "--fileset", "@/src/a.py"])

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        assert result.stdout.index("Frontier size") < result.stdout.index("passed=1")
        journal = [line for line in result.stdout.splitlines() if " <depmesh> " in line]
        assert "Processing audit" in journal[0]
        assert "Processing finished" in journal[-1]
        assert result.stdout.index(journal[-1]) < result.stdout.index("Frontier size")
        if protocol == "llm":
            assert result.stdout.index(journal[-1]) < result.stdout.index("--DEPMESH-CELL ")
        assert ["Total", "1", "passed=1"] in [line.split() for line in result.stdout.splitlines()]
        assert "Files examined" not in result.stdout
        if protocol == "llm":
            assert [line for line in result.stdout.splitlines() if line.startswith("type=")] == [
                "type=task_process",
                "type=task_summary",
            ]

    def test_soft_stop_after_accepts_a_compound_duration(
        self, cli: click.Command, automatic: list[str], mocker: MockerFixture
    ) -> None:
        process = mocker.spy(commands, "process_tasks")

        result, _ = task_payloads(cli, automatic, "process", "audit", "--soft-stop-after", "1m0.5s")

        assert process.call_args is not None
        assert process.call_args.kwargs["limits"].soft_stop_after == timedelta(seconds=60.5)
        assert result["frontier_size"] == 0
        assert (result["tasks_processed"], result["dispatches"], result["batches"]) == (2, 4, 2)

    def test_advances_dependent_tasks_as_prerequisites_finish(
        self, cli: click.Command, dependent_policies: list[str], tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        finish = 'processors.finish = {kind = "constant", input = ["pending"], output = ["passed"]}'
        path.write_text(path.read_text().replace(POLICY_STATUSES, f"{STATUS_LIST}\n{finish}"))
        before = task_payloads(cli, dependent_policies, "query", "--order-by", "task_id")

        result, summary = task_payloads(cli, dependent_policies, "process", "audit", "review")

        assert (result["frontier_size"], result["tasks_processed"]) == (0, 4)
        assert summary["policies"] == [
            {"policy": "audit", "tasks": 2, "statuses": {"passed": 2}},
            {"policy": "review", "tasks": 2, "statuses": {"passed": 2}},
        ]
        assert task_payloads(cli, dependent_policies, "query", "--order-by", "task_id") == [
            {**row, "status": "passed"} for row in before
        ]

    def test_dispatch_bound_allows_automatic_cycles_to_resume(
        self, cli: click.Command, automatic: list[str], tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text(path.read_text().replace('output = ["passed"]', 'output = ["pending"]'))
        args = ["process", "audit", "--fileset", "@/src/a.py", "--max-dispatches", "3"]

        for status in ("suspected", "pending"):
            result, summary = task_payloads(cli, automatic, *args)

            assert result["frontier_size"] == 1
            assert (result["tasks_processed"], result["dispatches"], result["batches"]) == (1, 3, 3)
            assert summary["statuses"] == {status: 1}

    def test_status_removed_from_policy_fails_processing_but_remains_queryable(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        task_payloads(cli, scanned, "mark", "failed", "audit", "--fileset", "@/src/a.py")
        before = task_payloads(cli, scanned, "query", "--order-by", "task_id")
        path = tmp_path / "depmesh.toml"
        audit = POLICY_STATUSES.replace(', "failed"', "")
        path.write_text(path.read_text().replace(POLICY_STATUSES, audit, 1))
        configure_failing_journal(tmp_path)
        options = [*scanned, "-p", "automation", "tasks", "process", "audit"]

        result = CliRunner().invoke(cli, options)

        assert result.exit_code == 1
        assert not result.stderr
        start, failure, error, warning = cell_payloads(json_lines(result.stdout))
        assert [start["type"], failure["type"]] == ["journal", "journal"]
        assert "Processing failed" in str(failure["content"])
        assert (error["type"], error["code"]) == ("error", "status_not_allowed")
        assert (error["policy"], error["status"]) == ("audit", "failed")
        assert warning["type"] == "warning"
        assert "exit code 7" in str(warning["message"])
        assert task_payloads(cli, scanned, "query", "--order-by", "task_id") == before

    def test_action_request_takes_priority_over_combined_limits(
        self, cli: click.Command, action_policies: list[str]
    ) -> None:
        first, second = task_payloads(cli, action_policies, "query", "audit")
        args = ["process", "audit", "--max-dispatches", "1", "--soft-stop-after", "1m", "--jobs", "2"]
        result, summary, request = task_payloads(cli, action_policies, *args)

        assert result["frontier_size"] == 2
        assert result["dispatches"] == 1
        assert summary["statuses"] == {"pending": 1, "suspected": 1}
        assert request["type"] == "action_request"
        assert request["content"] == "Review suspected for @/src/a.py and @/tests/test_a.py. Evidence []"
        assert request["transitions"] == ["passed", "pending"]
        assert task_payloads(cli, action_policies, "query", "audit", "--order-by", "task_id") == [
            {**first, "status": "suspected"},
            second,
        ]

    def test_returns_only_the_first_pending_request_and_preserves_it_on_retry(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        first_id = before[0]["task_id"]
        cells = task_payloads(cli, scanned, "process", "audit", "review")

        result, summary, request = cells
        assert result == {
            "type": "task_process",
            "frontier_size": 4,
            "tasks_processed": 0,
            "dispatches": 0,
            "batches": 0,
            "content": None,
        }
        assert summary["type"] == "task_summary"
        assert summary["statuses"] == {"pending": 4}
        assert request["type"] == "action_request"
        assert first_id == "T-1-b"
        assert ActionRequestId(str(request["action_request_id"])).number > 0
        assert request["content"] == f"Review audit {first_id} for @/src/a.py and @/tests/test_a.py."
        assert request["transitions"] == ["passed", "failed"]
        assert task_payloads(cli, scanned, "process", "audit", "review") == cells
        assert task_payloads(cli, scanned, "query") == before

    def test_equivalent_stdin_paths_policies_and_limits_reuse_the_request(
        self, cli: click.Command, configured_policies: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with (tmp_path / "depmesh.toml").open("a", encoding="utf-8") as config:
            config.write(f'\n[policies.excluded]\nrelation = "tests"\n{POLICY_STATUSES}\n')
        monkeypatch.chdir(tmp_path / "src")
        first = task_payloads(
            cli,
            configured_policies,
            "process",
            "--scan",
            "--soft-stop-after",
            "1m",
            "--fileset",
            "-",
            "review",
            "audit",
            stdin=b"src/b.py\nsrc/./a.py\nsrc/a.py\n",
        )

        repeated = task_payloads(
            cli,
            configured_policies,
            "process",
            "--scan",
            "--jobs",
            "1",
            "--soft-stop-after",
            "60s",
            "--fileset",
            "-",
            "audit",
            "review",
            "audit",
            stdin=b"src/./a.py\n@/src/b.py\nsrc/b.py\n",
        )

        assert first[1]["policies"] == [
            {"policy": "audit", "tasks": 2, "statuses": {"pending": 2}},
            {"policy": "review", "tasks": 2, "statuses": {"pending": 2}},
        ]
        assert first[-1]["type"] == "action_request"
        assert repeated == first
        assert task_payloads(cli, configured_policies, "query", "excluded") == []

    @pytest.mark.parametrize(
        "options",
        [
            ["--max-dispatches", "2"],
            ["--soft-stop-after", "1m"],
            ["--jobs", "2"],
            ["--scan"],
            ["review"],
            ["--fileset", "sources"],
            ["--fileset", "sources | tests"],
            ["--fileset", "@/src/a.py"],
        ],
    )
    def test_changed_arguments_replace_the_request_only_for_the_same_task(
        self, cli: click.Command, scanned: list[str], options: list[str]
    ) -> None:
        _, _, original = task_payloads(cli, scanned, "process", "audit")
        other = task_payloads(cli, scanned, "process", "audit", "--fileset", "@/src/b.py")

        _, _, replacement = task_payloads(cli, scanned, "process", "audit", *options)

        assert replacement["content"] == original["content"]
        assert replacement["action_request_id"] != original["action_request_id"]
        assert task_payloads(cli, scanned, "process", "audit", *options)[-1] == replacement
        assert task_payloads(cli, scanned, "process", "audit", "--fileset", "@/src/b.py") == other

    @pytest.fixture
    def command_processors(self, tmp_path: Path, scanned: list[str]) -> list[str]:
        path = tmp_path / "depmesh.toml"
        start = [sys.executable, "assess.py", "check $HOME", ""]
        finish = [sys.executable, "review.py"]
        custom = f"""statuses = ["pending", "suspected", "passed"]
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
        path.write_text(path.read_text().replace(POLICY_STATUSES, custom, 1))
        return scanned

    @staticmethod
    @pytest.mark.parametrize(
        ("setting", "options", "jobs"),
        [("", [], 1), ("jobs = 2", [], 2), ("jobs = 2", ["--jobs", "1"], 1), ("", ["--jobs", "2"], 2)],
    )
    def test_drains_the_requested_number_of_concurrent_commands_before_the_request(
        cli: click.Command,
        tmp_path: Path,
        action_policies: list[str],
        setting: str,
        options: list[str],
        jobs: int,
    ) -> None:
        path = tmp_path / "depmesh.toml"
        settings = f"""processors.start.kind = "command"
processors.start.command = {json.dumps([sys.executable, "assess.py"])}
processors.start.batch_by = "pair"
processors.start.timeout = "5s"
"""
        config = path.read_text().replace('processors.start.kind = "constant"', settings)
        path.write_text(f"{setting}\n{config}")
        (tmp_path / "assess.py").write_text(
            f"""import json
import sys
import time
from pathlib import Path

task = json.load(sys.stdin)
Path(str(task["task_id"]) + ".ready").touch()
while len(list(Path().glob("*.ready"))) < {jobs}:
    time.sleep(0.01)
print(json.dumps(dict(task_id=task["task_id"], status="suspected")))
""",
            encoding="utf-8",
        )
        args = ["audit"]

        result, _, request = task_payloads(cli, action_policies, "process", "audit", *options)

        assert result["frontier_size"] == 2
        assert (result["tasks_processed"], result["dispatches"], result["batches"]) == (jobs, jobs, jobs)
        stopped = task_payloads(cli, action_policies, "query", *args, "--status", "suspected")
        assert len(stopped) == jobs
        assert request["type"] == "action_request"
        assert str(stopped[0]["source"]) in str(request["content"])

    def test_command_processor_can_query_its_task_but_cannot_mark_it(
        self, cli: click.Command, tmp_path: Path, command_processors: list[str]
    ) -> None:
        (tmp_path / "assess.py").write_text(
            f"""import json
import subprocess
import sys

task = json.load(sys.stdin)
command = [sys.executable, "-m", "depmesh", *{command_processors!r}, "-p", "automation", "tasks"]
options = dict(cwd={str(Path.cwd())!r}, capture_output=True, timeout=10)
query = subprocess.run([*command, "query", "--task", task["task_id"]], check=True, **options)
mark = subprocess.run([*command, "mark", "passed", "--task", task["task_id"]], **options)
assert mark.returncode == 3 and json.loads(mark.stdout)["code"] == "lock_timeout"
row = json.loads(query.stdout)
print(json.dumps(dict(task_id=row["task_id"], status="passed", report=row["status"])))
""",
            encoding="utf-8",
        )

        result, _ = task_payloads(cli, command_processors, "process", "audit", "--max-dispatches", "1")

        assert result["tasks_processed"] == 1
        (passed,) = task_payloads(cli, command_processors, "query", "audit", "--status", "passed")
        assert passed["report"] == "pending"

    def test_mixed_command_batch_stops_and_resumes_with_each_task_report(
        self, cli: click.Command, tmp_path: Path, command_processors: list[str]
    ) -> None:
        for module in "cde":
            touch(tmp_path / f"src/{module}.py")
            touch(tmp_path / f"tests/test_{module}.py")
        args = ["audit"]
        task_payloads(cli, command_processors, "scan", *args)
        before = task_payloads(cli, command_processors, "query", *args)
        (tmp_path / "assess.py").write_text(
            r"""import json
import sys
from pathlib import Path

assert sys.argv[1:] == ["check $HOME", ""]
for line in reversed(list(sys.stdin.buffer)):
    task = json.loads(line)
    assert Path(task["source"]).is_file()
    assert Path(task["target"]).is_file()
    decision = {"task_id": task["task_id"], "status": "passed"}
    if task["source"] in ("src/b.py", "src/e.py"):
        decision.update(status="suspected", report="Résumé\n" + task["source"])
    print(json.dumps(decision, ensure_ascii=False))
""",
            encoding="utf-8",
        )

        limited, _ = task_payloads(cli, command_processors, "process", "audit", "--max-dispatches", "5")

        assert limited["frontier_size"] == 2
        assert (limited["tasks_processed"], limited["dispatches"], limited["batches"]) == (5, 5, 1)
        assert task_payloads(cli, command_processors, "query", *args, "--status", "passed") == [
            {**before[i], "status": "passed"} for i in (0, 2, 3)
        ]
        (tmp_path / "review.py").write_text(
            """import json
import sys
from pathlib import Path

data = sys.stdin.buffer.read()
Path("review.jsonl").write_bytes(data)
first, second = map(json.loads, data.splitlines())
print(json.dumps({"task_id": second["task_id"], "status": "passed", "report": ""}))
print(json.dumps({"task_id": first["task_id"], "status": "passed"}), end="")
""",
            encoding="utf-8",
        )

        resumed, _ = task_payloads(cli, command_processors, "process", "audit")

        assert resumed["frontier_size"] == 0
        assert (resumed["tasks_processed"], resumed["dispatches"], resumed["batches"]) == (2, 2, 1)
        review = json_lines((tmp_path / "review.jsonl").read_text(encoding="utf-8"))
        assert [(row["task_id"], row["status"], row["report"]) for row in review] == [
            (before[1]["task_id"], "suspected", "Résumé\nsrc/b.py"),
            (before[4]["task_id"], "suspected", "Résumé\nsrc/e.py"),
        ]
        assert task_payloads(cli, command_processors, "query", *args, "--order-by", "task_id") == [
            {**row, "status": "passed", "report": report}
            for row, report in zip(before, [None, "Résumé\nsrc/b.py", None, None, ""], strict=True)
        ]

    @pytest.mark.parametrize("invalid", [2, "T-2-b", "AR-2-c"])
    def test_invalid_command_task_id_leaves_the_whole_batch_unchanged(
        self, cli: click.Command, tmp_path: Path, command_processors: list[str], invalid: int | str
    ) -> None:
        before = task_payloads(cli, command_processors, "query", "audit")
        (tmp_path / "assess.py").write_text(
            f"""import json
import sys

first, second = map(json.loads, sys.stdin)
assert second["task_id"] == "T-2-c"
print(json.dumps(dict(task_id=first["task_id"], status="passed")))
print(json.dumps(dict(task_id={invalid!r}, status="passed")))
""",
            encoding="utf-8",
        )
        options = [*command_processors, "-p", "automation", "tasks", "process", "audit"]

        result = CliRunner().invoke(cli, options)

        assert result.exit_code == 3
        assert not result.stderr
        (error,) = processing_payloads(result.stdout)
        assert (error["code"], error["task_id"]) == ("invalid_processor_response", before[0]["task_id"])
        assert task_payloads(cli, command_processors, "query", "audit") == before

    def test_timeout_reports_the_first_id_and_leaves_the_batch_unchanged(
        self, cli: click.Command, tmp_path: Path, command_processors: list[str]
    ) -> None:
        path = tmp_path / "depmesh.toml"
        option = 'processors.start.timeout = "50ms"'
        path.write_text(path.read_text().replace("[policies.audit]", f"[policies.audit]\n{option}"))
        (tmp_path / "assess.py").write_text("import time\ntime.sleep(3)", encoding="utf-8")
        before = task_payloads(cli, command_processors, "query")
        options = [*command_processors, "-p", "automation", "tasks", "process", "audit"]

        result = CliRunner().invoke(cli, options)

        assert result.exit_code == 3
        assert not result.stderr
        (error,) = processing_payloads(result.stdout)
        assert (error["type"], error["code"]) == ("error", "processor_timed_out")
        assert (error["policy"], error["processor"], error["task_id"]) == ("audit", "start", before[0]["task_id"])
        assert task_payloads(cli, command_processors, "query") == before

    def test_command_changes_a_file_and_only_unaffected_decisions_are_saved_before_rescan(
        self, cli: click.Command, tmp_path: Path, command_processors: list[str]
    ) -> None:
        args = ["audit"]
        first, stale = task_payloads(cli, command_processors, "query", *args)
        (tmp_path / "assess.py").write_text(
            """import json
import sys
from pathlib import Path

for line in sys.stdin:
    print(json.dumps({"task_id": json.loads(line)["task_id"], "status": "passed"}))
Path("tests/test_b.py").write_text("changed")
""",
            encoding="utf-8",
        )
        options = [*command_processors, "-p", "automation", "tasks", "process", "audit"]

        result = CliRunner().invoke(cli, options)

        assert result.exit_code == 3
        assert not result.stderr
        (error,) = processing_payloads(result.stdout)
        assert (error["type"], error["code"], error["task_id"]) == ("error", "stale_task", stale["task_id"])
        assert all(fragment in str(error["content"]) for fragment in ("tasks process", "--scan"))
        assert task_payloads(cli, command_processors, "query", *args, "--order-by", "task_id") == [
            {**first, "status": "passed"},
            stale,
        ]
        resumed, summary = task_payloads(cli, command_processors, "process", "audit", "--scan")
        assert (resumed["frontier_size"], resumed["tasks_processed"]) == (0, 1)
        assert summary["statuses"] == {"passed": 2}
        assert task_payloads(cli, command_processors, "query", *args, "--obsolete") == [stale]
        (replacement,) = task_payloads(cli, command_processors, "query", *args, "--source", "@/src/b.py")
        assert replacement["task_id"] != stale["task_id"]

    def test_process_help_covers_work_bounds_and_continuation(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["tasks", "process", "--help"])

        assert result.exit_code == 0
        help_text = " ".join(result.stdout.split())
        assert "--max-dispatches" in help_text
        assert "--soft-stop-after" in help_text
        assert "--at-most" not in help_text
        assert "--launch-window" not in help_text
        assert "--scan" in help_text
        assert "--jobs" in help_text
        assert "--all" not in help_text
        assert "--frontier" not in help_text
        assert "--match" not in help_text
        assert "--relation" not in help_text
        assert "POLICY..." in help_text
        assert "--policy" not in help_text
        assert "Automatic cycles can run indefinitely" in help_text
        assert "resume if the frontier size is positive" in help_text
        assert "depmesh skill usage" in help_text
        assert "depmesh policies" in help_text

    @pytest.fixture
    def codex_cli_processors(self, tmp_path: Path, scanned: list[str]) -> list[str]:
        path = tmp_path / "depmesh.toml"
        custom = """statuses = ["pending", "suspected", "passed"]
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
        path.write_text(path.read_text().replace(POLICY_STATUSES, custom, 1))
        return scanned

    def test_codex_cli_stops_on_a_candidate_then_resumes_only_that_task_with_its_report(
        self, cli: click.Command, tmp_path: Path, codex_cli_processors: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_codex(
            tmp_path,
            monkeypatch,
            r"""import json
tasks = json.loads(prompt.splitlines()[-1])["tasks"]
if "--model=validator" in args:
    assert "Compare the tests with their sources." in prompt
    first, second = tasks
    assert (first["task_id"], second["task_id"]) == ("T-1-b", "T-2-c")
    decisions = [
        dict(task_id=second["task_id"], status="suspected", report="Résumé\nCheck b.py."),
        dict(task_id=first["task_id"], status="passed", report=None),
    ]
else:
    assert "--model=reviewer" in args and "--effort=high" in args
    assert "Review the evidence independently." in prompt
    (task,) = tasks
    assert task["status"] == "suspected"
    assert task["report"] == "Résumé\nCheck b.py."
    decisions = [dict(task_id=task["task_id"], status="passed", report=None)]
write_text(response, json.dumps(dict(decisions=decisions, error=None)))
""",
        )
        args = ["audit"]
        first, second = task_payloads(cli, codex_cli_processors, "query", *args)

        limited, _ = task_payloads(cli, codex_cli_processors, "process", "audit", "--max-dispatches", "2")

        assert limited["frontier_size"] == 1
        assert (limited["dispatches"], limited["batches"]) == (2, 1)
        candidate = {**second, "status": "suspected", "report": "Résumé\nCheck b.py."}
        assert task_payloads(cli, codex_cli_processors, "query", *args, "--status", "suspected") == [candidate]

        resumed, _ = task_payloads(cli, codex_cli_processors, "process", "audit")

        assert resumed["frontier_size"] == 0
        assert (resumed["tasks_processed"], resumed["dispatches"], resumed["batches"]) == (1, 1, 1)
        assert task_payloads(cli, codex_cli_processors, "query", *args, "--order-by", "task_id") == [
            {**first, "status": "passed"},
            {**candidate, "status": "passed"},
        ]

    def test_codex_cli_assessment_failure_reports_an_error_without_a_success_summary(
        self, cli: click.Command, tmp_path: Path, codex_cli_processors: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_codex(tmp_path, monkeypatch, """write_text(response, '{"decisions":[],"error":"Missing evidence."}')""")
        before = task_payloads(cli, codex_cli_processors, "query", "audit")
        args = [*codex_cli_processors, "-p", "automation", "tasks", "process", "audit"]

        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 3
        assert not result.stderr
        (error,) = processing_payloads(result.stdout)
        assert (error["type"], error["code"]) == ("error", "assessment_failed")
        assert (error["policy"], error["processor"], error["reason"]) == ("audit", "validate", "Missing evidence.")
        assert error["task_id"] == before[0]["task_id"]
        assert task_payloads(cli, codex_cli_processors, "query", "audit") == before


class TestCompleteActionRequest:
    @pytest.mark.parametrize("options", [[], ["--no-continue"]])
    def test_failed_journal_forwarding_preserves_the_decision_and_continuation_option(
        self, cli: click.Command, tmp_path: Path, action_policies: list[str], options: list[str]
    ) -> None:
        _, _, request = task_payloads(cli, action_policies, "process", "audit", "--max-dispatches", "1")
        request_id = str(request["action_request_id"])
        configure_failing_journal(tmp_path)
        args = [*action_policies, "-p", "automation", "complete-action-request", request_id, "passed", *options]

        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        event, *cells, warning = cell_payloads(json_lines(result.stdout))
        assert event["type"] == "journal"
        assert event["content"] == f"Completed action request {request_id} with status 'passed'"
        assert warning["type"] == "warning"
        assert "exit code 7" in str(warning["message"])
        expected = ["task_mark"]
        if not options:
            expected.extend(["task_process", "task_summary", "action_request"])
            assert cells[-1]["action_request_id"] != request_id
        assert [cell["type"] for cell in cells if cell["type"] != "journal"] == expected
        rows = task_payloads(cli, action_policies, "query", "audit", "--order-by", "task_id")
        assert [row["status"] for row in rows] == ["passed", "pending" if options else "suspected"]
        retry = CliRunner().invoke(cli, args)
        assert retry.exit_code == 1
        (error,) = cell_payloads(json_lines(retry.stdout))
        assert error["code"] == "action_request_unavailable"

    @pytest.mark.parametrize("protocol", ["human", "llm"])
    def test_printed_completion_commands_work_with_custom_paths_and_statuses(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, protocol: str
    ) -> None:
        path = tmp_path / "custom rules.toml"
        status = "-needs review"
        config = Path(scanned[1]).read_text()
        path.write_text(config.replace("failed =", f'"{status}" =').replace('"failed"', f'"{status}"'))
        options = ["--config", str(path), "--cache-dir", str(tmp_path / "reviewer's cache")]
        args = [*options, "-p", protocol, "tasks", "process", "--scan", "audit", "review"]

        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 0, (result.exception, result.stdout)
        assert not result.stderr
        assert result.stdout.index("Frontier size") < result.stdout.index("pending=2")
        assert result.stdout.index("pending=2") < result.stdout.index("Review audit")
        if protocol == "llm":
            assert [line for line in result.stdout.splitlines() if line.startswith("type=")] == [
                "type=task_process",
                "type=task_summary",
                "type=action_request",
            ]
        commands = [shlex.split(line) for line in result.stdout.splitlines() if " complete-action-request " in line]
        assert len(commands) == 2
        for command, destination in zip(commands, ["passed", status], strict=True):
            assert command[0] == "depmesh"
            assert command[-1] == destination
            if protocol == "llm":
                assert "-p" in command and command[command.index("-p") + 1] == "llm"

        first, *others = task_payloads(cli, options, "query")
        repeated = task_payloads(cli, options, "process", "--scan", "audit", "review")
        assert repeated[-1]["action_request_id"] == commands[0][-2]
        completed = CliRunner().invoke(cli, commands[1][1:])
        assert completed.exit_code == 0, (completed.exception, completed.stdout, completed.stderr)
        assert not completed.stderr
        assert completed.stdout.index("tasks_changed") < completed.stdout.index("Frontier size")
        assert f"Review audit {others[0]['task_id']} for @/src/b.py" in completed.stdout
        if protocol == "llm":
            assert [line for line in completed.stdout.splitlines() if line.startswith("type=")] == [
                "type=task_mark",
                "type=task_process",
                "type=task_summary",
                "type=action_request",
            ]
        assert task_payloads(cli, options, "query", "--order-by", "task_id") == [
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
    def test_no_continue_updates_only_the_requested_task(
        self,
        cli: click.Command,
        action_policies: list[str],
        arguments: list[str],
        expected_status: str,
        expected_report: str | None,
    ) -> None:
        args = ["audit"]
        report = "Evidence for {target}\nRésumé"
        task_payloads(cli, action_policies, "mark", "suspected", *args, "--fileset", "@/src/a.py", "--report", report)
        in_order = ["query", "--order-by", "task_id"]
        first, *others = task_payloads(cli, action_policies, *in_order)
        counts, _, request = task_payloads(cli, action_policies, "process", "audit")
        assert counts["dispatches"] == 0
        assert request["type"] == "action_request"
        assert request["content"] == f"Review suspected for @/src/a.py and @/tests/test_a.py. Evidence [{report}]"
        request_id = str(request["action_request_id"])
        options = [*action_policies, "-p", "automation", "complete-action-request", request_id, "--no-continue"]

        result = CliRunner().invoke(cli, [*options, *arguments], input=" Revised résumé\r\n".encode())

        assert result.exit_code == 0, (result.exception, result.stdout)
        assert not result.stderr
        event, mark = cell_payloads(json_lines(result.stdout))
        assert event["type"] == "journal"
        assert event["actor_id"] == "depmesh"
        assert event["content"] == f"Completed action request {request_id} with status {expected_status!r}"
        assert mark == {"type": "task_mark", "content": None, "tasks_changed": 1}
        assert task_payloads(cli, action_policies, *in_order) == [
            {**first, "status": expected_status, "report": expected_report},
            *others,
        ]

    def test_only_the_replacement_can_continue_with_its_own_selection(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        _, _, original = task_payloads(cli, scanned, "process", "audit", "review")
        _, _, replacement = task_payloads(cli, scanned, "process", "audit", "--fileset", "@/src/a.py")
        options = [*scanned, "-p", "automation", "complete-action-request"]

        rejected = CliRunner().invoke(cli, [*options, str(original["action_request_id"]), "failed"])

        assert rejected.exit_code == 1
        (error,) = cell_payloads(json_lines(rejected.stdout))
        assert error["code"] == "action_request_unavailable"
        assert task_payloads(cli, scanned, "query") == before

        completed = CliRunner().invoke(cli, [*options, str(replacement["action_request_id"]), "passed"])

        assert completed.exit_code == 0, completed.stdout
        marked, counts, summary = processing_payloads(completed.stdout)
        assert marked == {"type": "task_mark", "tasks_changed": 1, "content": None}
        assert counts["frontier_size"] == 0
        assert summary["policies"] == [{"policy": "audit", "tasks": 1, "statuses": {"passed": 1}}]
        assert task_payloads(cli, scanned, "query", "--order-by", "task_id") == [
            {**before[0], "status": "passed"},
            *before[1:],
        ]

    @pytest.mark.parametrize(("options", "jobs"), [([], "2"), (["--jobs", "3"], "3")])
    def test_continuation_keeps_the_effective_job_count_after_the_project_default_changes(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, options: list[str], jobs: str
    ) -> None:
        path = tmp_path / "depmesh.toml"
        config = path.read_text()
        path.write_text(f"jobs = 2\n{config}")
        _, _, request = task_payloads(cli, scanned, "process", "audit", *options)
        path.write_text(f"jobs = 1\n{config}")
        args = [*scanned, "-p", "automation", "complete-action-request", str(request["action_request_id"]), "passed"]

        completed = CliRunner().invoke(cli, args)

        assert completed.exit_code == 0, completed.stdout
        _, _, _, following = processing_payloads(completed.stdout)
        assert following == task_payloads(cli, scanned, "process", "audit", "--jobs", jobs)[-1]
        default = task_payloads(cli, scanned, "process", "audit")[-1]
        assert following["action_request_id"] != default["action_request_id"]

    def test_continuation_reuses_stdin_paths_with_fresh_processing_limits(
        self, cli: click.Command, action_policies: list[str], mocker: MockerFixture
    ) -> None:
        clock = mocker.patch("depmesh.processing.application.monotonic", return_value=0.0)
        args = ["process", "--scan", "audit", "--fileset", "-", "--max-dispatches", "1", "--soft-stop-after", "1m"]
        initial, _, request = task_payloads(cli, action_policies, *args, stdin=b"src/a.py\nsrc/b.py\n")
        assert initial["dispatches"] == 1
        options = [*action_policies, "-p", "automation", "complete-action-request"]
        report = "Check completed.\n"
        clock.return_value = 120.0

        completed = CliRunner().invoke(
            cli, [*options, str(request["action_request_id"]), "passed", "--report", "-"], input=report
        )

        assert completed.exit_code == 0, completed.stdout
        marked, counts, summary, following = processing_payloads(completed.stdout)
        assert marked == {"type": "task_mark", "content": None, "tasks_changed": 1}
        assert (counts["frontier_size"], counts["tasks_processed"], counts["dispatches"]) == (1, 1, 1)
        assert summary["policies"] == [{"policy": "audit", "tasks": 2, "statuses": {"passed": 1, "suspected": 1}}]
        assert following["type"] == "action_request"
        assert following["action_request_id"] != request["action_request_id"]
        assert "@/src/b.py" in str(following["content"])
        rows = task_payloads(cli, action_policies, "query", "audit", "--order-by", "task_id")
        assert [(row["source"], row["status"], row["report"]) for row in rows] == [
            ("@/src/a.py", "passed", report),
            ("@/src/b.py", "suspected", None),
        ]

    def test_continuation_repeats_scan_and_resolves_the_expression_and_policy_modes_again(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        initial, _, request = task_payloads(
            cli, scanned, "process", "--scan", "--fileset", "changes & sources", "audit", "review"
        )
        assert initial["frontier_size"] == 2
        assert "@/src/b.py" in str(request["content"])
        touch(tmp_path / "src/c.py")
        touch(tmp_path / "tests/test_c.py")
        config = tmp_path / "depmesh.toml"
        updated = config.read_text().replace("print('src/b.py')", "print('src/c.py')")
        config.write_text(updated.replace('match = "source"', 'match = "target"'))
        options = [*scanned, "-p", "automation", "complete-action-request", str(request["action_request_id"])]

        result = CliRunner().invoke(cli, [*options, "passed"])

        assert result.exit_code == 0, result.stdout
        _, counts, summary, following = processing_payloads(result.stdout)
        assert counts["frontier_size"] == 1
        assert summary["policies"] == [
            {"policy": "audit", "tasks": 0, "statuses": {}},
            {"policy": "review", "tasks": 1, "statuses": {"pending": 1}},
        ]
        assert "@/src/c.py" in str(following["content"])

    def test_continuation_failure_reports_the_saved_decision_and_consumes_the_request(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        _, _, request = task_payloads(cli, scanned, "process", "audit", "--fileset", "changes")
        config = tmp_path / "depmesh.toml"
        config.write_text(config.read_text().replace("print('src/b.py')", "raise SystemExit(7)"))
        options = [*scanned, "-p", "automation", "complete-action-request", str(request["action_request_id"])]

        result = CliRunner().invoke(cli, [*options, "passed"])

        assert result.exit_code == 3
        errors = processing_payloads(result.stdout)
        assert all(cell["type"] == "error" for cell in errors)
        assert [cell["code"] for cell in errors] == ["fileset_command_failed", "action_request_continuation_failed"]
        assert errors[1]["action_request_id"] == request["action_request_id"]
        assert "tasks process" in str(errors[1]["content"])
        (stored,) = task_payloads(cli, scanned, "query", "--status", "passed")
        assert (stored["policy"], stored["source"]) == ("audit", "@/src/b.py")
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
            ["T-42-Q", "passed"],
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
            (["passed", "--report", "first", "--report", "second"], 1, "invalid_arguments"),
            (["passed", "--report", "-", "--report", "second"], 1, "invalid_arguments"),
            (["passed", "--report", "first", "--report", "-"], 1, "invalid_arguments"),
            (["passed", "--report", "-"], 3, "report_read_failed"),
        ],
    )
    def test_rejects_invalid_transitions_and_reports_without_changing_tasks(
        self, cli: click.Command, action_policies: list[str], arguments: list[str], exit_code: int, code: str
    ) -> None:
        _, _, request = task_payloads(cli, action_policies, "process", "audit")
        before = task_payloads(cli, action_policies, "query")
        options = [*action_policies, "-p", "automation", "complete-action-request", str(request["action_request_id"])]

        result = CliRunner().invoke(cli, [*options, *arguments], input=b"\xff")

        assert result.exit_code == exit_code
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", code)
        assert task_payloads(cli, action_policies, "query") == before
        assert task_payloads(cli, action_policies, "process", "audit")[-1] == request

    @pytest.mark.parametrize("scan", [["--all"], ["review"]], ids=["all", "other_policy"])
    def test_rejects_a_request_after_scan_invalidates_its_pending_task(
        self, cli: click.Command, tmp_path: Path, scanned: list[str], scan: list[str]
    ) -> None:
        _, _, request = task_payloads(cli, scanned, "process", "audit")
        (tmp_path / "src/a.py").write_text("changed")
        task_payloads(cli, scanned, "scan", *scan)
        before = task_payloads(cli, scanned, "query")
        obsolete = task_payloads(cli, scanned, "query", "--obsolete")
        options = [*scanned, "-p", "automation", "complete-action-request", str(request["action_request_id"])]

        result = CliRunner().invoke(cli, [*options, "passed"])

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "action_request_unavailable")
        assert task_payloads(cli, scanned, "query") == before
        assert task_payloads(cli, scanned, "query", "--obsolete") == obsolete


class TestSummarizeTasks:
    def test_group_help_lists_summary(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["tasks", "--help"])

        assert result.exit_code == 0
        assert "summary" in result.stdout.partition("Commands")[2].split()

    @pytest.mark.parametrize(
        "arguments",
        [
            ["--limit", "1"],
            ["--frontier"],
            ["--allow-late"],
            ["--fields", "policy"],
            ["--order-by", "target"],
            ["--obsolete"],
            ["--report", "details"],
            ["--all"],
            ["--task", "0"],
            ["--older-than", "0s"],
            ["--status", ""],
            ["2_bad"],
        ],
    )
    def test_rejects_malformed_filters_and_unsupported_arguments(
        self, cli: click.Command, arguments: list[str]
    ) -> None:
        result = CliRunner().invoke(cli, ["-p", "automation", "tasks", "summary", *arguments])

        assert result.exit_code == 2
        assert not result.stdout
        assert arguments[0] in result.stderr

    def test_unfiltered_summary_counts_all_current_tasks_after_a_narrow_scan(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        (scan,) = task_payloads(cli, scanned, "scan", "audit")
        assert scan["tasks"] == 2
        task_payloads(cli, scanned, "mark", "failed", "audit", "--fileset", "@/src/b.py", "--report", "details")
        before = task_payloads(cli, scanned, "query")

        assert task_payloads(cli, scanned, "summary") == [
            {
                "type": "task_summary",
                "policies": [
                    {"policy": "audit", "tasks": 2, "statuses": {"failed": 1, "pending": 1}},
                    {"policy": "review", "tasks": 2, "statuses": {"pending": 2}},
                ],
                "tasks": 4,
                "statuses": {"failed": 1, "pending": 3},
                "content": None,
            }
        ]
        assert task_payloads(cli, scanned, "query") == before

    @pytest.mark.parametrize(
        ("filters", "policies"),
        [
            (["--fileset", "changes", "audit"], ["audit"]),
            (["--fileset", "@/tests/test_b.py"], ["audit", "review"]),
            (["--fileset", "@/src/b.py", "--match", "source", "--status", "failed"], ["audit", "review"]),
            (["--fileset", "changes", "--match", "source"], ["audit", "review"]),
            (["--fileset", "changes | tests", "--match", "both"], ["audit", "review"]),
            (["review"], ["review"]),
            (["review", "audit", "review", "--status", "failed"], ["audit", "review"]),
            (["--source", "@/src/a.py", "--source", "@/src/missing.py"], ["audit", "review"]),
            (["--target", "@/tests/test_b.py", "--status", "pending"], ["audit", "review"]),
            (["--status", "unknown"], ["audit", "review"]),
        ],
    )
    def test_counts_the_same_tasks_as_an_unlimited_query(
        self, cli: click.Command, scanned: list[str], filters: list[str], policies: list[str]
    ) -> None:
        task_payloads(cli, scanned, "mark", "failed", "audit", "--fileset", "@/src/b.py")
        rows = task_payloads(cli, scanned, "query", *filters)
        expected = []
        for policy in policies:
            statuses = Counter(row["status"] for row in rows if row["policy"] == policy)
            expected.append({"policy": policy, "tasks": statuses.total(), "statuses": dict(statuses)})

        assert task_payloads(cli, scanned, "summary", *filters) == [
            {
                "type": "task_summary",
                "policies": expected,
                "tasks": len(rows),
                "statuses": dict(Counter(row["status"] for row in rows)),
                "content": None,
            }
        ]

    def test_empty_stdin_keeps_participating_policies_with_zero_counts(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        (summary,) = task_payloads(cli, scanned, "summary", "--fileset", "-", "--match", "either", stdin=b"")

        assert summary["tasks"] == 0
        assert summary["statuses"] == {}
        assert summary["policies"] == [
            {"policy": "audit", "tasks": 0, "statuses": {}},
            {"policy": "review", "tasks": 0, "statuses": {}},
        ]

    def test_age_counts_only_unchanged_results(self, cli: click.Command, aged_results: list[str]) -> None:
        task_payloads(cli, aged_results, "mark", "failed", "--all", "--status", "failed", "--report", "initial")
        task_payloads(cli, aged_results, "mark", "failed", "--status", "failed", "review", "--report", "revised")

        (summary,) = task_payloads(cli, aged_results, "summary", "--older-than", "1d12h")

        assert summary["policies"] == [
            {"policy": "audit", "tasks": 1, "statuses": {"failed": 1}},
            {"policy": "review", "tasks": 0, "statuses": {}},
        ]
        assert summary["tasks"] == 1
        assert summary["statuses"] == {"failed": 1}

    def test_repeated_task_ids_match_once_and_intersect_with_other_filters(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        first, _, review, _ = task_payloads(cli, scanned, "query")
        ids = ["--task", str(first["task_id"])] * 2 + ["--task", str(review["task_id"])]

        (summary,) = task_payloads(cli, scanned, "summary", *ids, "audit")

        assert summary["policies"] == [{"policy": "audit", "tasks": 1, "statuses": {"pending": 1}}]

    def test_selection_error_emits_only_the_diagnostic(self, cli: click.Command, scanned: list[str]) -> None:
        args = [*scanned, "-p", "automation", "tasks", "summary", "--fileset", "missing"]
        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        expected = UnknownFilesetArgument(fileset=FilesetName("missing"))
        assert (error["type"], error["code"]) == ("error", expected.code)
        assert expected.format_message() in str(error["content"])


class TestTaskFields:
    @pytest.mark.parametrize("values", [None, []])
    def test_omitted_option_preserves_the_default(self, values: list[str] | None) -> None:
        assert _task_fields("--fields", values).unwrap() is None

    def test_trims_names_without_reordering_them(self) -> None:
        result = _task_fields("--fields", [" report , task_id, target_state "])

        assert result.unwrap() == (TaskField.report, TaskField.task_id, TaskField.target_state)

    @pytest.mark.parametrize(
        "values",
        [
            [" "],
            [",policy"],
            ["policy,"],
            ["policy,,status"],
            ["status, status"],
            ["policy", "status"],
            ["type"],
            ["Policy"],
        ],
    )
    def test_rejects_the_whole_option(self, values: list[str]) -> None:
        (error,) = _task_fields("--order-by", values).unwrap_err()

        assert isinstance(error, cli_errors.InvalidArguments)
        assert "--order-by" in error.reason


class TestQueryTasks:
    def test_endpoint_filters_keep_stored_paths_when_files_become_symlinks(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        source = tmp_path / "src/b.py"
        target = tmp_path / "tests/test_b.py"
        source.unlink()
        source.symlink_to(tmp_path / "src/a.py")
        target.unlink()
        target.symlink_to(target)

        (task,) = task_payloads(
            cli, scanned, "query", "audit", "--source", str(source), "--target", "@/tests/test_b.py"
        )

        assert (task["source"], task["target"]) == ("@/src/b.py", "@/tests/test_b.py")
        assert (task["source_state"], task["target_state"]) == ("present", "present")

    def test_projects_checked_task_ids_in_numeric_order(
        self, cli: click.Command, configured_policies: list[str], tmp_path: Path
    ) -> None:
        for module in "cde":
            touch(tmp_path / f"src/{module}.py")
            touch(tmp_path / f"tests/test_{module}.py")
        task_payloads(cli, configured_policies, "scan", "--all")
        task_payloads(cli, configured_policies, "mark", "passed", "--task", "T-10-k")
        filters = ["--task", "T-10-k", "--task", "T-2-c"]

        rows = task_payloads(
            cli, configured_policies, "query", *filters, "--order-by", "task_id", "--fields", "task_id"
        )

        assert rows == [
            {"type": "task", "task_id": "T-2-c", "content": None},
            {"type": "task", "task_id": "T-10-k", "content": None},
        ]

    def test_order_by_alone_keeps_full_tasks_and_breaks_ties_in_queue_order(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        audit_a, audit_b, review_a, review_b = task_payloads(cli, scanned, "query")
        task_payloads(cli, scanned, "mark", "passed", "audit")
        task_payloads(cli, scanned, "mark", "pending", "audit")

        rows = task_payloads(cli, scanned, "query", "--order-by", "target")

        assert rows == [review_a, audit_a, review_b, audit_b]

    def test_orders_pending_tasks_by_omitted_fields_before_limiting(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        options = ["--status", "pending", "--fields", "policy, relation, report", "--order-by", "target, policy"]

        rows = task_payloads(cli, scanned, "query", *options, "--limit", "2")

        assert rows == [
            {"type": "task", "policy": name, "relation": "tests", "report": None, "content": None}
            for name in ("audit", "review")
        ]
        assert task_payloads(cli, scanned, "query") == before

    @pytest.mark.parametrize("protocol", ["human", "llm"])
    def test_text_shows_only_requested_columns_in_order(
        self, cli: click.Command, scanned: list[str], protocol: str
    ) -> None:
        args = [
            *scanned,
            "-p",
            protocol,
            "tasks",
            "query",
            "--fields",
            "target,task_id,policy",
            "audit",
            "--fileset",
            "@/src/b.py",
        ]

        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 0, result.exception
        assert not result.stderr
        lines = result.stdout.splitlines()
        if protocol == "llm":
            assert "type=tasks" in lines
            lines = lines[lines.index("") + 1 : -1]
        assert [line.split() for line in lines if line] == [
            ["target", "task_id", "policy"],
            ["@/tests/test_b.py", "T-2-c", "audit"],
        ]

    @pytest.mark.parametrize("option", ["--fields", "--order-by"])
    @pytest.mark.parametrize(
        "values", [[""], ["policy, ,status"], ["policy, policy"], ["Target"], ["id"], ["policy", "target"]]
    )
    def test_rejects_invalid_field_lists_before_reading_stdin(
        self, cli: click.Command, tmp_path: Path, option: str, values: list[str]
    ) -> None:
        write_project(tmp_path)
        options = ["--config", str(tmp_path / "depmesh.toml"), "-p", "automation"]
        fields = [part for value in values for part in (option, value)]
        args = [*options, "tasks", "query", "--fileset", "-", "--match", "either", *fields]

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
            "tasks",
            "query",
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
        ("match", "indices"),
        [("source", [0, 2]), ("target", [1, 3]), ("either", [0, 1, 2, 3]), ("both", [])],
    )
    def test_exact_paths_match_canonical_endpoints_in_queue_order(
        cli: click.Command, scanned: list[str], match: str, indices: list[int]
    ) -> None:
        rows = task_payloads(cli, scanned, "query")
        expression = "@/tests/test_b.py | @/src/a.py"

        matches = task_payloads(cli, scanned, "query", "--fileset", expression, "--match", match)

        assert matches == [rows[i] for i in indices]

    def test_stdin_paths_start_at_the_configuration_root(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path / "src")
        rows = task_payloads(cli, scanned, "query")
        paths = b"src/a.py\r\nsrc/./a.py\n@/tests/test_a.py"

        matches = task_payloads(cli, scanned, "query", "--fileset", "-", "--match", "both", stdin=paths)

        assert matches == [rows[0], rows[2]]

    @pytest.mark.parametrize(
        ("expression", "indices"),
        [
            ("@/src/**/*.py", [0, 2]),
            ('glob("@/src/b.py")', []),
            ("@/src/./b.py", [1, 3]),
            ('exact("@/src/b.py")', [1, 3]),
            ("-", [1, 3]),
            ("changes & @/src/*.py", [1, 3]),
        ],
    )
    def test_selection_of_deleted_paths_preserves_the_stored_file_state(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, expression: str, indices: list[int]
    ) -> None:
        rows = task_payloads(cli, scanned, "query")
        (tmp_path / "src/b.py").unlink()

        matches = task_payloads(cli, scanned, "query", "--fileset", expression, stdin=b"src/b.py\n")

        assert matches == [rows[i] for i in indices]

    @pytest.mark.parametrize(
        ("expression", "indices"),
        [
            ('sources[module="a"] | tests[module="a"]', [0, 2]),
            ("(sources | tests) - changes", [0, 2]),
            ("[]", []),
        ],
    )
    def test_matches_both_endpoints_against_the_expression_result(
        self, cli: click.Command, scanned: list[str], expression: str, indices: list[int]
    ) -> None:
        rows = task_payloads(cli, scanned, "query")

        matches = task_payloads(cli, scanned, "query", "--fileset", expression, "--match", "both")

        assert matches == [rows[i] for i in indices]

    def test_direct_filesets_support_static_and_composed_selections_including_a_declared_all(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        with path.open("a") as config:
            config.write(
                '\n[filesets]\nall = "@/src/a.py"\n"v-2.changed" = "changes & sources"\n'
                'paired = "all | @/tests/test_a.py"\n'
            )
        rows = task_payloads(cli, scanned, "query")
        (tmp_path / "src/b.py").unlink()

        assert task_payloads(cli, scanned, "query", "--fileset", "all", "--match", "source") == [rows[0], rows[2]]
        assert task_payloads(cli, scanned, "query", "--fileset", "paired", "--match", "both") == [rows[0], rows[2]]
        assert task_payloads(cli, scanned, "query", "--fileset", "sources", "--match", "source") == [rows[0], rows[2]]
        assert task_payloads(cli, scanned, "query", "--fileset", "v-2.changed", "--match", "source") == [
            rows[1],
            rows[3],
        ]

    def test_direct_fileset_applies_across_policies_before_frontier_and_limit(
        self, cli: click.Command, dependent_policies: list[str]
    ) -> None:
        _, _, _, review_b = task_payloads(cli, dependent_policies, "query")
        filters = ["--fileset", "changes", "--match", "source", "--status", "pending", "--frontier", "--limit", "1"]

        assert task_payloads(cli, dependent_policies, "query", *filters) == [review_b]

    @pytest.mark.parametrize(
        "arguments",
        [
            ["--match", "source"],
            ["--fileset", "-", "--match", "both", "--match", "source"],
            ["--fileset", "sources", "--fileset", "changes", "--match", "source"],
        ],
    )
    def test_rejects_missing_or_conflicting_selection_arguments(
        self, cli: click.Command, scanned: list[str], arguments: list[str]
    ) -> None:
        result = CliRunner().invoke(cli, [*scanned, "-p", "automation", "tasks", "query", *arguments], input=b"\xff")

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "invalid_arguments")
        assert "--all" not in str(error["content"])

    @pytest.mark.parametrize("name", ["Changes", "all"])
    def test_direct_fileset_must_be_declared(self, cli: click.Command, scanned: list[str], name: str) -> None:
        selection = ["--fileset", name, "--match", "source"]

        result = CliRunner().invoke(cli, [*scanned, "-p", "automation", "tasks", "query", *selection])

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        expected = UnknownFilesetArgument(fileset=FilesetName(name))
        assert (error["type"], error["code"], error["fileset"]) == ("error", expected.code, name)
        assert expected.format_message() in str(error["content"])
        assert "filesets list" in str(error["content"])

    def test_obsolete_rejects_frontier_even_when_no_tasks_are_obsolete(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        result = CliRunner().invoke(cli, [*scanned, "-p", "automation", "tasks", "query", "--obsolete", "--frontier"])

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "invalid_arguments")
        assert "--obsolete" in str(error["content"])
        assert "--frontier" in str(error["content"])

    def test_frontier_applies_active_prerequisites_before_the_pending_limit(
        self, cli: click.Command, dependent_policies: list[str]
    ) -> None:
        audit_a, audit_b, review_a, review_b = task_payloads(cli, dependent_policies, "query")

        limited = task_payloads(cli, dependent_policies, "query", "--status", "pending", "--frontier", "--limit", "1")

        assert limited == [review_a]
        assert task_payloads(cli, dependent_policies, "query", "audit", "--frontier") == [audit_a, audit_b]
        assert task_payloads(cli, dependent_policies, "query") == [audit_a, audit_b, review_a, review_b]

    def test_frontier_treats_exactly_the_matching_statuses_as_unresolved(
        self, cli: click.Command, dependent_policies: list[str]
    ) -> None:
        audit_a, _, review_a, review_b = task_payloads(cli, dependent_policies, "query")
        task_payloads(cli, dependent_policies, "mark", "failed", "--task", str(review_a["task_id"]))
        failed = {**review_a, "status": "failed"}

        assert task_payloads(cli, dependent_policies, "query", "--frontier", "--status", "pending") == [
            audit_a,
            review_b,
        ]
        statuses = ["--status", "pending", "--status", "failed"]
        assert task_payloads(cli, dependent_policies, "query", "--frontier", *statuses) == [failed, review_b]
        assert task_payloads(cli, dependent_policies, "query", "--frontier") == [failed, review_b]

    @pytest.mark.usefixtures("dependent_policies")
    def test_applies_age_before_frontier_and_limit(self, cli: click.Command, aged_results: list[str]) -> None:
        (audit,) = task_payloads(cli, aged_results, "query", "audit", "--status", "failed")
        task_payloads(cli, aged_results, "mark", "passed", "review")

        assert task_payloads(cli, aged_results, "query", "--older-than", "1d", "--frontier", "--limit", "1") == [audit]

    def test_fractional_duration_matches_only_after_the_threshold(
        self, cli: click.Command, scanned: list[str], mocker: MockerFixture
    ) -> None:
        clock = mocker.patch.object(time, "time_ns", return_value=time.time_ns() + 1000)
        task_payloads(cli, scanned, "mark", "passed", "audit")
        completed = task_payloads(cli, scanned, "query", "--status", "passed")
        assert len(completed) == 2

        clock.return_value += 90 * 60 * 1_000_000_000
        assert task_payloads(cli, scanned, "query", "--older-than", "1.5h") == []
        clock.return_value += 1000
        assert task_payloads(cli, scanned, "query", "--older-than", "1.5h") == completed

    @pytest.mark.parametrize(
        "filters",
        [["--older-than", "200000000d"], ["--older-than", "1d", "--status", "pending"]],
        ids=["large-age", "pending"],
    )
    def test_age_filters_with_no_matches_succeed(
        self, cli: click.Command, aged_results: list[str], filters: list[str]
    ) -> None:
        assert task_payloads(cli, aged_results, "query", *filters) == []

    def test_group_help_lists_query(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["tasks", "--help"])

        assert result.exit_code == 0
        assert "query" in result.stdout.partition("Commands")[2].split()

    @pytest.mark.parametrize(
        ("option", "value"),
        [
            ("--match", "any"),
            ("--task", "0"),
            ("--task", "-1"),
            ("--task", "one"),
            ("--task", "42"),
            ("--task", "T-0-a"),
            ("--task", "T-42-q"),
            ("--task", "AR-42-Q"),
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
        result = CliRunner().invoke(cli, ["-p", "automation", "tasks", "query", option, value])

        assert result.exit_code == 2
        assert not result.stdout
        assert option in result.stderr

    @pytest.mark.parametrize(
        "argument", ["--all", "--unconfigured", "--allow-late", "--selector", "--outdated", "2_bad"]
    )
    def test_rejects_unsupported_arguments(self, cli: click.Command, argument: str) -> None:
        result = CliRunner().invoke(cli, ["-p", "automation", "tasks", "query", argument])

        assert result.exit_code == 2
        assert not result.stdout
        assert argument in result.stderr

    def test_reports_stored_endpoints_and_current_descriptions_for_a_reverse_policy(
        self, cli: click.Command, tmp_path: Path, scanned: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path / "src")
        (tmp_path / "src/b.py").unlink()
        (tmp_path / "tests/test_b.py").unlink()
        path = tmp_path / "depmesh.toml"
        path.write_text(path.read_text().replace("Check coverage.", "Updated criteria."))
        filters = [
            "audit",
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

        result = CliRunner().invoke(cli, [*scanned, "-p", "automation", "tasks", "query", *filters])

        assert result.exit_code == 0, result.exception
        assert not result.stderr
        (record,) = cell_payloads(json_lines(result.stdout))
        assert record == {
            "type": "task",
            "task_id": "T-2-c",
            "policy": "audit",
            "relation": "tests",
            "source": "@/src/b.py",
            "source_state": "present",
            "target": "@/tests/test_b.py",
            "target_state": "present",
            "policy_description": "Updated criteria.",
            "relation_description": "Tests related to the input artifacts.",
            "status": "pending",
            "report": None,
            "content": None,
        }

    def test_narrow_scan_does_not_limit_later_queries_or_reserve_batches(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        runner = CliRunner()
        args = [*scanned, "-p", "automation", "tasks"]
        limited = runner.invoke(cli, [*args, "scan", "audit"])
        assert limited.exit_code == 0, limited.stdout
        assert json.loads(limited.stdout)["tasks"] == 2

        def query(*filters: str) -> list[dict[str, object]]:
            result = runner.invoke(cli, [*args, "query", *filters])
            assert result.exit_code == 0, result.stdout
            return cell_payloads(json_lines(result.stdout))

        rows = query()
        assert [(row["policy"], row["source"]) for row in rows] == [
            ("audit", "@/src/a.py"),
            ("audit", "@/src/b.py"),
            ("review", "@/src/a.py"),
            ("review", "@/src/b.py"),
        ]
        assert query("audit", "--fileset", "@/src/b.py") == rows[1:2]
        assert query("--status", "pending", "--fileset", "changes", "--limit", "1") == rows[1:2]
        assert query("--status", "pending", "--limit", "1") == rows[:1]
        assert query("--status", "pending", "--limit", "2") == rows[:2]
        assert query("review", "audit", "--limit", "2") == rows[:2]
        assert query("--task", str(rows[3]["task_id"]), "--task", str(rows[0]["task_id"])) == [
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
            f'statuses = ["pending", "{status}"]\n'
            f'processors.start = {{ kind = "constant", input = ["pending"], output = ["{status}"] }}'
        )
        config = original.replace("[statuses]", f'[statuses]\n"{status}" = "Needs review."')
        path.write_text(config.replace(POLICY_STATUSES, custom, 1))
        (first,) = task_payloads(cli, scanned, "query", "audit", "--limit", "1")
        task_payloads(cli, scanned, "mark", status, "--task", str(first["task_id"]), "--report", report)
        path.write_text(original)
        args = [*scanned, "-p", "automation", "tasks", "query", "--status"]

        result = CliRunner().invoke(cli, [*args, status])
        trimmed = CliRunner().invoke(cli, [*args, status.strip()])

        assert result.exit_code == trimmed.exit_code == 0
        (row,) = cell_payloads(json_lines(result.stdout))
        assert (row["task_id"], row["status"], row["report"]) == (first["task_id"], status, report)
        assert not trimmed.stdout

    @pytest.mark.parametrize("protocol", ["human", "llm"])
    def test_text_identifies_the_selected_task(self, cli: click.Command, scanned: list[str], protocol: str) -> None:
        result = CliRunner().invoke(
            cli, [*scanned, "-p", protocol, "tasks", "query", "audit", "--fileset", "@/src/b.py"]
        )

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        for field in ("audit", "@/src/b.py", "@/tests/test_b.py", "pending", "Check coverage."):
            assert field in result.stdout
        assert "@/src/a.py" not in result.stdout
        if protocol == "llm":
            assert "type=tasks" in result.stdout.splitlines()

    @pytest.mark.parametrize("protocol", ["human", "llm"])
    def test_text_shares_descriptions_across_one_ordered_listing(
        self, cli: click.Command, scanned: list[str], protocol: str
    ) -> None:
        result = CliRunner().invoke(cli, [*scanned, "-p", protocol, "tasks", "query", "--limit", "3"])

        assert result.exit_code == 0, result.stdout
        assert not result.stderr
        lines = result.stdout.splitlines()
        if protocol == "llm":
            assert result.stdout.count(" BEGIN--\n") == 1
            assert lines.count("kind=tasks") == lines.count("type=tasks") == 1
        assert result.stdout.count("Check coverage.") == 1
        assert result.stdout.count("Tests related to the input artifacts.") == 1
        assert "Artifacts tested by the input artifacts." not in result.stdout
        rows = [line.split() for line in lines if line.lstrip().startswith("T-")]
        assert rows == [
            ["T-1-b", "pending", "audit", "@/src/a.py", "@/tests/test_a.py"],
            ["T-2-c", "pending", "audit", "@/src/b.py", "@/tests/test_b.py"],
            ["T-3-d", "pending", "review", "@/src/a.py", "@/tests/test_a.py"],
        ]

    @pytest.mark.parametrize("protocol", ["human", "llm", "automation"])
    @pytest.mark.usefixtures("scanned")
    def test_empty_cache_emits_no_tasks(self, cli: click.Command, tmp_path: Path, protocol: str) -> None:
        options = ["--config", str(tmp_path / "depmesh.toml"), "--cache-dir", str(tmp_path / "other")]
        result = CliRunner().invoke(cli, [*options, "-p", protocol, "tasks", "query"])

        assert result.exit_code == 0, result.exception
        assert not result.stdout
        assert not result.stderr

    @pytest.mark.parametrize("option", ["--source", "--target"])
    def test_invalid_path_preserves_original_spelling(
        self, cli: click.Command, scanned: list[str], option: str
    ) -> None:
        invalid = "@/src/../../outside.py"
        result = CliRunner().invoke(cli, [*scanned, "-p", "automation", "tasks", "query", option, invalid])

        assert result.exit_code == 1
        assert not result.stderr
        assert_error_cells(
            json_lines(result.stdout),
            [cli_errors.InvalidArguments(reason=InvalidProjectPath(path=invalid).format_message())],
        )

    @pytest.mark.parametrize(
        ("arguments", "indices"),
        [
            (["--fileset", "@/tests/test_b.py"], [3]),
            (["--fileset", "tests"], [2, 3]),
            (["--fileset", 'tests[module="b"]'], [3]),
            (["--fileset", "-"], [3]),
        ],
    )
    def test_direct_filters_inherit_the_match_mode_from_each_policy(
        self, cli: click.Command, scanned: list[str], arguments: list[str], indices: list[int]
    ) -> None:
        rows = task_payloads(cli, scanned, "query")

        selected = task_payloads(cli, scanned, "query", *arguments, stdin=b"tests/test_b.py\n")

        assert selected == [rows[i] for i in indices]


class TestValidateReport:
    @pytest.mark.parametrize(("status", "report"), [("pending", None), ("passed", [""]), ("passed", ["-"])])
    def test_accepts_a_single_report_only_for_results(self, status: str, report: list[str] | None) -> None:
        _validate_report(report, status=status).unwrap()

    @pytest.mark.parametrize(("status", "report"), [("pending", [""]), ("passed", ["one", "two"])])
    def test_rejects_a_report_for_pending_or_repeated_options(self, status: str, report: list[str]) -> None:
        assert _validate_report(report, status=status).is_err(cli_errors.InvalidArguments)


class TestReportValue:
    def test_omission_preserves_the_existing_report(self) -> None:
        assert _report_value(None).unwrap() is None

    @pytest.mark.parametrize("text", ["", " Last \n"])
    def test_preserves_literal_text(self, text: str) -> None:
        assert _report_value([text]).unwrap() == text

    def test_hyphen_reads_stdin(self, mocker: MockerFixture) -> None:
        with TextIOWrapper(BytesIO(b"stdin\r\n")) as stream:
            mocker.patch.object(sys, "stdin", stream)
            assert _report_value(["-"]).unwrap() == "stdin\r\n"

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


class TestMarkTasks:
    def test_mistyped_id_rejects_all_tasks_before_reading_the_report(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        filters = ["--task", "T-1-b", "--task", "T-2-b", "--report", "-"]
        args = [*scanned, "-p", "automation", "tasks", "mark", "passed", *filters]

        result = CliRunner().invoke(cli, args, input=b"\xff")

        assert result.exit_code == 2
        assert not result.stdout
        assert "--task" in result.stderr
        assert "tasks query" in result.stderr
        assert task_payloads(cli, scanned, "query") == before

    def test_result_awaiting_review_survives_rescan_until_manual_requeue(
        self, cli: click.Command, tmp_path: Path, scanned: list[str], mocker: MockerFixture
    ) -> None:
        path = tmp_path / "depmesh.toml"
        custom = """statuses = ["pending", "suspected", "passed"]
processors.start = { kind = "constant", input = ["pending"], output = ["suspected"] }
processors.review = { kind = "command", command = ["./unused"], input = ["suspected"], output = ["passed"] }"""
        path.write_text(path.read_text().replace(POLICY_STATUSES, custom, 1))
        (original,) = task_payloads(cli, scanned, "query", "audit", "--fileset", "@/src/b.py")
        task = ["--task", str(original["task_id"])]
        task_payloads(cli, scanned, "mark", "suspected", *task, "--report", "Check the example.")
        expected = {**original, "status": "suspected", "report": "Check the example."}
        advance_two_days(mocker)

        (scan,) = task_payloads(cli, scanned, "scan", "audit")

        assert scan["tasks_created"] == 0
        assert scan["statuses"] == {"pending": 1, "suspected": 1}
        assert task_payloads(cli, scanned, "query", "--status", "pending", *task) == []
        assert task_payloads(cli, scanned, "query", "--older-than", "1d", *task) == [expected]
        assert task_payloads(cli, scanned, "query", "--frontier", *task) == [expected]
        (marked,) = task_payloads(cli, scanned, "mark", "pending", *task)
        assert marked["tasks_changed"] == 1
        assert task_payloads(cli, scanned, "query", *task) == [original]

    def test_default_updates_only_matching_current_pending_ids(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        current, obsolete = task_payloads(cli, scanned, "query", "audit")
        (tmp_path / "src/b.py").write_text("changed")
        task_payloads(cli, scanned, "scan", "--all")
        (tmp_path / "src/a.py").write_text("not yet scanned")
        ids = ["--task", str(current["task_id"]), "--task", str(obsolete["task_id"]), "--task", "T-999-qh"]
        filters = ["--status", "pending", *ids]

        assert task_payloads(cli, scanned, "query", *filters) == [current]
        for report, expected in [("details", 1), ("retry", 0)]:
            marked = task_payloads(cli, scanned, "mark", "failed", *filters, "--report", report)
            assert marked == [{"type": "task_mark", "tasks_changed": expected, "content": None}]

        assert task_payloads(cli, scanned, "query", "--status", "failed") == [
            {**current, "status": "failed", "report": "details"}
        ]
        assert task_payloads(cli, scanned, "query", "--obsolete", *ids) == [obsolete]

    def test_late_result_stays_with_its_file_version_until_a_revert(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, mocker: MockerFixture
    ) -> None:
        selection = ["audit", "--fileset", "@/src/b.py"]
        (original,) = task_payloads(cli, scanned, "query", *selection)
        task = ["--task", str(original["task_id"])]
        source = tmp_path / "src/b.py"
        source.write_text("changed")
        task_payloads(cli, scanned, "scan", "audit")
        (replacement,) = task_payloads(cli, scanned, "query", *selection)
        assert replacement["task_id"] != original["task_id"]
        assert replacement["status"] == "pending"
        assert task_payloads(cli, scanned, "query", "--obsolete", *task) == [original]
        assert task_payloads(cli, scanned, "query", "--frontier", *selection) == [replacement]
        (summary,) = task_payloads(cli, scanned, "summary", *selection)
        assert summary["statuses"] == {"pending": 1}

        advance_two_days(mocker)
        assert task_payloads(cli, scanned, "query", "--obsolete", "--older-than", "1d") == []
        mark = ["mark", "failed", *task, "--allow-late", "--status", "pending", "--report", "details"]
        (marked,) = task_payloads(cli, scanned, *mark)

        assert marked["tasks_changed"] == 1
        retry = CliRunner().invoke(cli, [*scanned, "-p", "automation", "tasks", *mark])
        assert retry.exit_code == 1
        (error,) = cell_payloads(json_lines(retry.stdout))
        assert (error["code"], error["task_id"]) == ("task_not_current", original["task_id"])
        assert f"depmesh tasks query --task {original['task_id']}" in str(error["content"])
        assert f"depmesh tasks query --obsolete --task {original['task_id']}" in str(error["content"])
        expected = {**original, "status": "failed", "report": "details"}
        assert task_payloads(cli, scanned, "query", "--obsolete", *task) == [expected]
        assert task_payloads(cli, scanned, "query", *selection) == [replacement]
        (pending,) = task_payloads(cli, scanned, "query", "--obsolete", "--status", "pending")
        assert pending["policy"] == "review"

        source.write_text("")
        (scan,) = task_payloads(cli, scanned, "scan", "audit")
        assert scan["tasks_created"] == 0
        assert scan["tasks_removed"] == 2
        assert task_payloads(cli, scanned, "query", *selection) == [expected]
        assert task_payloads(cli, scanned, "query", "--obsolete") == []

    def test_updates_all_matches_including_tasks_that_are_blocked(
        self, cli: click.Command, dependent_policies: list[str]
    ) -> None:
        before = task_payloads(cli, dependent_policies, "query")

        assert task_payloads(cli, dependent_policies, "mark", "passed", "--all") == [
            {"type": "task_mark", "tasks_changed": 4, "content": None}
        ]
        assert task_payloads(cli, dependent_policies, "query") == [{**row, "status": "passed"} for row in before]

    def test_group_help_lists_mark(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["tasks", "--help"])

        assert result.exit_code == 0
        assert "mark" in result.stdout.partition("Commands")[2].split()

    @pytest.mark.parametrize(
        "arguments",
        [
            ["--all"],
            ["", "--all"],
            ["passed", "2_bad"],
            ["passed", "--task", "0"],
            ["passed", "--task", "T-1-b", "--if-current"],
            ["passed", "--older-than", "0s"],
            ["passed", "--status", ""],
            ["passed", "--all", "--limit", "1"],
            ["passed", "--all", "--frontier"],
            ["passed", "--all", "--fields", "policy"],
            ["passed", "--all", "--order-by", "target"],
            ["passed", "--all", "--obsolete"],
            ["passed", "--match", "any"],
        ],
    )
    def test_rejects_malformed_arguments_and_query_only_options(
        self, cli: click.Command, arguments: list[str]
    ) -> None:
        result = CliRunner().invoke(cli, ["-p", "automation", "tasks", "mark", *arguments])

        assert result.exit_code == 2
        assert not result.stdout
        assert result.stderr

    @pytest.mark.parametrize(
        "arguments",
        [
            ["failed", "--report", "-"],
            ["passed", "--allow-late", "--all", "--report", "-"],
            ["passed", "audit", "--allow-late", "--fileset", "-"],
            ["pending", "--task", "T-1-b", "--allow-late", "--fileset", "-"],
            ["passed", "--all", "--match", "target"],
            ["passed", "--all", "--fileset", "-", "--match", "either", "--report", "-"],
            ["passed", "--all", "--report", "-", "--report", "text"],
            ["passed", "--all", "--report", "text", "--report", "-"],
            ["passed", "--all", "--report", "one", "--report", "two", "--fileset", "-"],
            ["passed", "--all", "--older-than", "1d", "--older-than", "1d", "--report", "-"],
            ["passed", "--all", "--fileset", "-", "--fileset", "changes"],
            ["pending", "--all", "--report", ""],
            ["pending", "--all", "--report", "-"],
        ],
    )
    def test_rejects_invalid_requests_before_reading_stdin_or_writing_tasks(
        self, cli: click.Command, scanned: list[str], arguments: list[str]
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        result = CliRunner().invoke(cli, [*scanned, "-p", "automation", "tasks", "mark", *arguments], input=b"\xff")

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = json_lines(result.stdout)
        assert (error["type"], error["code"]) == ("error", "invalid_arguments")
        assert task_payloads(cli, scanned, "query") == before

    def test_allow_late_requires_ids_before_running_a_fileset_command(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text(path.read_text().replace("print('src/b.py')", "from pathlib import Path; Path('ran').touch()"))
        args = [*scanned, "-p", "automation", "tasks", "mark", "passed", "audit", "--allow-late"]

        result = CliRunner().invoke(cli, [*args, "--fileset", "changes", "--match", "source"])

        assert result.exit_code == 1
        assert not (tmp_path / "ran").exists()
        (error,) = cell_payloads(json_lines(result.stdout))
        assert error["code"] == "invalid_arguments"
        assert "--allow-late" in str(error["content"])
        assert "--task" in str(error["content"])

    @staticmethod
    @pytest.mark.parametrize(
        ("filters", "indices"),
        [
            (["--all"], [0, 1, 2, 3]),
            (["review", "audit", "review"], [0, 1, 2, 3]),
            (["audit"], [0, 1]),
            (["review", "--task", "T-2-c", "--task", "T-3-d"], [2]),
            (["--all", "--status", "failed"], []),
            (["--all", "--fileset", "@/tests/test_b.py"], [3]),
            (["--all", "--fileset", "changes"], [1, 3]),
            (["--all", "--fileset", "@/src/a.py | @/tests/test_a.py", "--match", "both"], [0, 2]),
            (["--all", "--fileset", "changes", "--match", "source"], [1, 3]),
            (["review", "--fileset", "sources - changes", "--match", "source"], [2]),
            (["--all", "--source", "a.py"], [0, 2]),
            (["--all", "--target", "../tests/test_b.py"], [1, 3]),
            (["review", "--source", "@/src/b.py", "--status", "failed", "--status", "pending"], [3]),
        ],
    )
    def test_updates_only_matching_tasks(
        cli: click.Command,
        scanned: list[str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        filters: list[str],
        indices: list[int],
    ) -> None:
        monkeypatch.chdir(tmp_path / "src")
        rows = task_payloads(cli, scanned, "query")

        marked = task_payloads(cli, scanned, "mark", "passed", *filters)

        assert marked == [{"type": "task_mark", "tasks_changed": len(indices), "content": None}]
        assert task_payloads(cli, scanned, "query", "--status", "passed") == [
            {**rows[i], "status": "passed"} for i in indices
        ]
        assert task_payloads(cli, scanned, "query", "--status", "pending") == [
            row for i, row in enumerate(rows) if i not in indices
        ]

    @pytest.mark.parametrize(("protocol", "separator"), [("human", ": "), ("llm", "=")])
    def test_shows_changed_task_count_including_zero(
        self, cli: click.Command, scanned: list[str], protocol: str, separator: str
    ) -> None:
        for expected in [2, 0]:
            result = CliRunner().invoke(cli, [*scanned, "-p", protocol, "tasks", "mark", "passed", "audit"])
            assert result.exit_code == 0, result.stdout
            assert not result.stderr
            assert f"tasks_changed{separator}{expected}" in result.stdout.splitlines()
            if protocol == "llm":
                assert result.stdout.count(" BEGIN--\n") == 1
                assert "type=task_mark" in result.stdout.splitlines()

    @pytest.mark.parametrize("report", ["", " café\r\nline two\n"])
    def test_applies_one_stdin_report_to_every_selected_task(
        self, cli: click.Command, scanned: list[str], report: str
    ) -> None:
        marked = task_payloads(
            cli,
            scanned,
            "mark",
            "failed",
            "audit",
            "--fileset",
            "@/src/*.py",
            "--report",
            "-",
            stdin=report.encode(),
        )

        assert marked == [{"type": "task_mark", "tasks_changed": 2, "content": None}]
        rows = task_payloads(cli, scanned, "query", "--status", "failed")
        assert [row["report"] for row in rows] == [report, report]

    def test_stdin_selection_accepts_one_literal_report(self, cli: click.Command, scanned: list[str]) -> None:
        rows = task_payloads(cli, scanned, "query")
        filters = ["--all", "--fileset", "-", "--match", "target", "--report", "details"]

        (marked,) = task_payloads(cli, scanned, "mark", "failed", *filters, stdin=b"tests/test_a.py\n")

        assert marked["tasks_changed"] == 2
        assert task_payloads(cli, scanned, "query", "--status", "failed") == [
            {**rows[i], "status": "failed", "report": "details"} for i in (0, 2)
        ]
        assert task_payloads(cli, scanned, "query", "--status", "pending") == [rows[1], rows[3]]

    @pytest.mark.parametrize(
        ("expression", "code"),
        [
            ("changes | )", "invalid_fileset_expression"),
            ('changes | sources[unknown="x"]', "invalid_fileset_expression"),
            ("changes | absent", "unknown_fileset_argument"),
        ],
    )
    def test_invalid_expression_precedes_report_input(
        self, cli: click.Command, scanned: list[str], expression: str, code: str
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        args = [
            *scanned,
            "-p",
            "automation",
            "tasks",
            "mark",
            "failed",
            "audit",
            "--report",
            "-",
            "--fileset",
            expression,
        ]

        result = CliRunner().invoke(cli, args, input=b"\xff")

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", code)
        assert "--fileset" in str(error["content"])
        assert task_payloads(cli, scanned, "query") == before

    def test_invalid_report_input_preserves_tasks_without_evaluating_sources(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        path = tmp_path / "depmesh.toml"
        path.write_text(path.read_text().replace("print('src/b.py')", "from pathlib import Path; Path('ran').touch()"))
        args = [
            *scanned,
            "-p",
            "automation",
            "tasks",
            "mark",
            "failed",
            "--all",
            "--fileset",
            "changes & sources",
            "--report",
            "-",
        ]

        result = CliRunner().invoke(cli, args, input=b"\xff")

        assert result.exit_code == 3
        assert not result.stderr
        assert not (tmp_path / "ran").exists()
        (error,) = json_lines(result.stdout)
        assert error["code"] == ReportReadFailed(reason="").code
        assert task_payloads(cli, scanned, "query") == before

    @pytest.mark.parametrize("selection", [[], ["--fileset", "-", "--match", "either"]])
    def test_allow_late_rejects_the_entire_request_for_an_unavailable_id(
        self, cli: click.Command, scanned: list[str], selection: list[str]
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        filters = ["--allow-late", *selection, "--task", str(before[0]["task_id"]), "--task", "T-999-qh"]
        result = CliRunner().invoke(cli, [*scanned, "-p", "automation", "tasks", "mark", "passed", *filters])

        assert result.exit_code == 1
        assert not result.stderr
        expected = TaskNotCurrent(task_id=TaskId(999))
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"], error["task_id"]) == ("error", expected.code, "T-999-qh")
        assert expected.format_message() in str(error["content"])
        assert task_payloads(cli, scanned, "query") == before

    def test_disallowed_status_reports_policy_and_exact_status(self, cli: click.Command, scanned: list[str]) -> None:
        before = task_payloads(cli, scanned, "query")
        args = [*scanned, "-p", "automation", "tasks", "mark", " Passed ", "audit"]

        result = CliRunner().invoke(cli, args)

        assert result.exit_code == 1
        assert not result.stderr
        expected = StatusNotAllowed(policy=PolicyName("audit"), status=TaskStatus(" Passed "))
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", expected.code)
        assert (error["policy"], error["status"]) == ("audit", " Passed ")
        assert expected.format_message() in str(error["content"])
        assert task_payloads(cli, scanned, "query") == before

    def test_repeated_task_ids_change_once_and_requeue_after_survivors(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        rows = task_payloads(cli, scanned, "query")
        ids = ["--task", str(rows[1]["task_id"]), "--task", str(rows[0]["task_id"])]
        filters = [*ids, "--task", str(rows[0]["task_id"]), "--status", "pending"]

        for expected in [2, 0]:
            marked = task_payloads(cli, scanned, "mark", "failed", *filters, "--report", "details")
            assert marked == [{"type": "task_mark", "tasks_changed": expected, "content": None}]
        assert task_payloads(cli, scanned, "query", "--status", "pending", "--limit", "1") == rows[2:3]
        task_payloads(cli, scanned, "mark", "pending", "--all", "--status", "failed")
        assert task_payloads(cli, scanned, "query") == [*rows[2:], *rows[:2]]

    def test_age_filter_requeues_only_old_results_after_pending_work(
        self, cli: click.Command, aged_results: list[str]
    ) -> None:
        task_payloads(cli, aged_results, "mark", "passed", "audit", "--status", "failed")
        recent, old, *pending = task_payloads(cli, aged_results, "query")

        (marked,) = task_payloads(cli, aged_results, "mark", "pending", "--all", "--older-than", "12h")

        assert marked["tasks_changed"] == 1
        assert task_payloads(cli, aged_results, "query") == [
            recent,
            *pending,
            {**old, "status": "pending", "report": None},
        ]

    def test_rescan_reuses_the_original_result_and_report_after_a_revert(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, mocker: MockerFixture
    ) -> None:
        selection = ["audit", "--fileset", "@/src/b.py"]
        (row,) = task_payloads(cli, scanned, "query", *selection)
        task = ["--task", str(row["task_id"])]
        task_payloads(cli, scanned, "mark", "failed", *task, "--report", "Review the implementation.")
        expected = {**row, "status": "failed", "report": "Review the implementation."}
        assert task_payloads(cli, scanned, "query", *task) == [expected]

        advance_two_days(mocker)
        source = tmp_path / "src/b.py"
        source.write_text("changed")
        task_payloads(cli, scanned, "scan", "audit")
        assert task_payloads(cli, scanned, "query", *task) == []
        (replacement,) = task_payloads(cli, scanned, "query", *selection)
        assert replacement["task_id"] != row["task_id"]
        assert replacement["status"] == "pending"
        assert replacement["report"] is None

        source.write_text("")
        task_payloads(cli, scanned, "scan", "audit")
        assert task_payloads(cli, scanned, "query", *selection) == [expected]
        assert task_payloads(cli, scanned, "query", *selection, "--older-than", "1d") == [expected]


class TestDeleteTasks:
    def test_deletes_only_obsolete_pending_versions(
        self, cli: click.Command, scanned: list[str], tmp_path: Path
    ) -> None:
        task_payloads(cli, scanned, "mark", "passed", "audit", "--fileset", "@/src/b.py")
        completed, pending = task_payloads(cli, scanned, "query", "--source", "@/src/b.py")
        (tmp_path / "src/b.py").write_text("changed")
        task_payloads(cli, scanned, "scan", "--all")
        current = task_payloads(cli, scanned, "query")
        filters = ["--obsolete", "--status", "pending"]

        assert task_payloads(cli, scanned, "query", *filters) == [pending]
        (deleted,) = task_payloads(cli, scanned, "delete", "--all", *filters)

        assert deleted["tasks_removed"] == 1
        assert task_payloads(cli, scanned, "query", "--obsolete") == [completed]
        assert task_payloads(cli, scanned, "query") == current

    def test_group_help_lists_delete(self, cli: click.Command) -> None:
        result = CliRunner().invoke(cli, ["tasks", "--help"])

        assert result.exit_code == 0
        assert "delete" in result.stdout.partition("Commands")[2].split()

    @pytest.mark.parametrize(
        "arguments",
        [
            ["--limit", "1"],
            ["--frontier"],
            ["--allow-late"],
            ["--fields", "policy"],
            ["--order-by", "target"],
            ["--report", "details"],
            ["--task", "0"],
            ["--older-than", "0s"],
            ["--status", ""],
            ["2_bad"],
            ["--outdated"],
            ["--unconfigured"],
        ],
    )
    def test_rejects_malformed_filters_and_unsupported_arguments(
        self, cli: click.Command, arguments: list[str]
    ) -> None:
        result = CliRunner().invoke(cli, ["-p", "automation", "tasks", "delete", *arguments])

        assert result.exit_code == 2
        assert not result.stdout
        assert arguments[0] in result.stderr

    @pytest.mark.parametrize(
        "arguments",
        [
            ["--obsolete"],
            ["--all", "--fileset", "changes", "--fileset", "changes", "--match", "source"],
            ["audit", "--fileset", "-", "--fileset", "-", "--match", "source"],
            ["audit", "--fileset", "@/src/a.py", "--match", "target", "--match", "either"],
            ["--all", "--match", "either"],
        ],
    )
    def test_rejects_unsafe_combinations_before_deletion(
        self, cli: click.Command, scanned: list[str], arguments: list[str]
    ) -> None:
        before = task_payloads(cli, scanned, "query")

        result = CliRunner().invoke(cli, [*scanned, "-p", "automation", "tasks", "delete", *arguments], input=b"\xff")

        assert result.exit_code == 1
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"]) == ("error", "invalid_arguments")
        assert task_payloads(cli, scanned, "query") == before

    @staticmethod
    @pytest.mark.parametrize(
        ("filters", "indices"),
        [
            (["--all"], [0, 1, 2, 3]),
            (["review", "audit", "review"], [0, 1, 2, 3]),
            (["review"], [2, 3]),
            (["audit", "--task", "T-1-b", "--task", "T-3-d"], [0]),
            (["--all", "--status", "failed"], []),
            (["--all", "--fileset", "@/tests/test_b.py"], [3]),
            (["--all", "--fileset", "changes"], [1, 3]),
            (["--all", "--fileset", "@/src/a.py", "--match", "source"], [0, 2]),
            (["--all", "--fileset", "changes", "--match", "target"], []),
            (["--all", "--fileset", "@/tests/**/*.py", "--match", "target", "--source", "b.py"], [1, 3]),
            (["--all", "--fileset", "-", "--match", "either"], []),
            (["--all", "--source", "a.py"], [0, 2]),
            (["--all", "--target", "../tests/test_b.py"], [1, 3]),
            (["audit", "--source", "@/src/b.py", "--status", "failed", "--status", "pending"], [1]),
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
        rows = task_payloads(cli, scanned, "query")

        deleted = task_payloads(cli, scanned, "delete", *filters)

        assert deleted == [{"type": "task_delete", "tasks_removed": len(indices), "content": None}]
        assert task_payloads(cli, scanned, "query") == [row for i, row in enumerate(rows) if i not in indices]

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
        before = task_payloads(cli, scanned, "query")
        args = [
            *scanned,
            "-p",
            "automation",
            "tasks",
            "delete",
            "--all",
            "--fileset",
            "-",
            "--match",
            "source",
        ]

        result = CliRunner().invoke(cli, args, input=b"src/a.py\n" + invalid)

        assert result.exit_code == 3
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["type"], error["code"], error["line"]) == ("error", expected.code, 2)
        assert "--fileset -" in str(error["content"])
        assert expected.format_message() in str(error["content"])
        assert task_payloads(cli, scanned, "query") == before

    @pytest.mark.parametrize("scope", [[], ["--obsolete"]], ids=["current", "obsolete"])
    def test_age_deletes_only_previewed_visible_results(
        self, cli: click.Command, aged_results: list[str], tmp_path: Path, scope: list[str]
    ) -> None:
        task_payloads(cli, aged_results, "mark", "failed", "--all", "--source", "@/src/b.py")
        if scope:
            for name in ("a.py", "b.py"):
                (tmp_path / "src" / name).write_text("changed")
            task_payloads(cli, aged_results, "scan", "--all")
        audit, *survivors = task_payloads(cli, aged_results, "query", *scope)
        path = tmp_path / "depmesh.toml"
        original = path.read_text()
        path.write_text(original.partition("[policies.review]")[0])
        filters = [*scope, "--older-than", "1d"]

        assert task_payloads(cli, aged_results, "query", *filters) == [audit]
        (deleted,) = task_payloads(cli, aged_results, "delete", "--all", *filters)

        assert deleted["tasks_removed"] == 1
        path.write_text(original)
        assert task_payloads(cli, aged_results, "query", *scope) == survivors

    @pytest.mark.parametrize(
        "selection",
        [
            ["--fileset", "@/src/b.py", "audit"],
            ["--fileset", "sources & changes", "--match", "source", "audit"],
        ],
    )
    def test_deleting_one_previewed_result_prevents_reuse_only_for_that_policy_on_revert(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, selection: list[str]
    ) -> None:
        source = tmp_path / "src/b.py"
        task_payloads(cli, scanned, "mark", "failed", "--all", "--source", "@/src/b.py", "--report", "details")
        audit, review = task_payloads(cli, scanned, "query", "--status", "failed")
        source.write_text("changed")
        task_payloads(cli, scanned, "scan", "--all")
        current = task_payloads(cli, scanned, "query")
        filters = ["--obsolete", *selection, "--status", "failed"]

        assert task_payloads(cli, scanned, "query", "--obsolete") == [audit, review]
        assert task_payloads(cli, scanned, "query", *filters) == [audit]
        assert task_payloads(cli, scanned, "delete", *filters) == [
            {"type": "task_delete", "tasks_removed": 1, "content": None}
        ]
        assert task_payloads(cli, scanned, "query", "--obsolete") == [review]
        assert task_payloads(cli, scanned, "query") == current

        source.write_text("")
        task_payloads(cli, scanned, "scan", "--all")
        restored, fresh = task_payloads(cli, scanned, "query", "--source", "@/src/b.py")
        assert restored == review
        assert fresh["task_id"] != audit["task_id"]
        assert fresh == {**audit, "task_id": fresh["task_id"], "status": "pending", "report": None}

    @pytest.mark.parametrize("flags", [["--all"], ["--obsolete", "--all"]])
    def test_explicit_scope_removes_only_the_selected_versions(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, flags: list[str]
    ) -> None:
        task_payloads(cli, scanned, "mark", "passed", "--all", "--source", "@/src/a.py", "--report", "assessed")
        (tmp_path / "src/a.py").write_text("changed")
        task_payloads(cli, scanned, "scan", "--all")
        current = task_payloads(cli, scanned, "query")
        obsolete = task_payloads(cli, scanned, "query", "--obsolete")
        deleting_obsolete = "--obsolete" in flags

        assert task_payloads(cli, scanned, "delete", *flags) == [
            {"type": "task_delete", "tasks_removed": 2 if deleting_obsolete else 4, "content": None}
        ]
        assert task_payloads(cli, scanned, "query") == (current if deleting_obsolete else [])
        assert task_payloads(cli, scanned, "query", "--obsolete") == ([] if deleting_obsolete else obsolete)

    def test_task_ids_select_matches_once_and_ignore_unavailable_ids(
        self, cli: click.Command, scanned: list[str]
    ) -> None:
        first, *others = task_payloads(cli, scanned, "query")
        ids = ["--task", str(first["task_id"])] * 2 + ["--task", "T-999-qh"]

        for expected in [1, 0]:
            assert task_payloads(cli, scanned, "delete", *ids) == [
                {"type": "task_delete", "tasks_removed": expected, "content": None}
            ]
            assert task_payloads(cli, scanned, "query") == others

    @pytest.mark.parametrize(("protocol", "separator"), [("human", ": "), ("llm", "=")])
    def test_shows_removed_count_even_after_retry(
        self, cli: click.Command, scanned: list[str], protocol: str, separator: str
    ) -> None:
        for expected in [2, 0]:
            result = CliRunner().invoke(cli, [*scanned, "-p", protocol, "tasks", "delete", "audit"])
            assert result.exit_code == 0, result.stdout
            assert not result.stderr
            assert f"tasks_removed{separator}{expected}" in result.stdout.splitlines()
            if protocol == "llm":
                assert result.stdout.count(" BEGIN--\n") == 1
                assert "type=task_delete" in result.stdout.splitlines()
        assert task_payloads(cli, scanned, "query", "audit") == []


class TestDeleteUnconfiguredTasks:
    def test_help_explains_which_tasks_are_permanently_deleted(self, cli: click.Command) -> None:
        group = CliRunner().invoke(cli, ["tasks", "--help"])
        result = CliRunner().invoke(cli, ["tasks", "delete-unconfigured", "--help"])

        assert group.exit_code == result.exit_code == 0
        assert "depmesh policies" in " ".join(group.stdout.split())
        assert "delete-unconfigured" in group.stdout.partition("Commands")[2].split()
        help_text = " ".join(result.stdout.split())
        assert "without confirmation" in help_text
        assert "temporarily removed policies" in help_text
        assert "no policies are configured" in help_text
        assert "every task" in help_text

    @pytest.mark.parametrize(
        "arguments",
        [
            ["audit"],
            ["--all"],
            ["--obsolete"],
            ["--task", "T-1-b"],
            ["--fileset", "-"],
            ["--match", "source"],
            ["--source", "@/src/a.py"],
            ["--target", "@/tests/test_a.py"],
            ["--status", "pending"],
            ["--older-than", "1d"],
        ],
    )
    def test_rejects_names_and_filters_before_deleting_hidden_tasks(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, arguments: list[str]
    ) -> None:
        before = task_payloads(cli, scanned, "query")
        path = tmp_path / "depmesh.toml"
        original = path.read_text()
        path.write_text("version = 3\n")

        result = CliRunner().invoke(cli, [*scanned, "tasks", "delete-unconfigured", *arguments], input=b"\xff")

        assert result.exit_code == 2
        assert not result.stdout
        assert arguments[0] in result.stderr
        path.write_text(original)
        assert task_payloads(cli, scanned, "query") == before

    @pytest.mark.parametrize(("removed_policy", "expected_count"), [("review", 3), ("audit", 6)])
    def test_removes_hidden_versions_and_keeps_tasks_of_configured_policies(
        self, cli: click.Command, scanned: list[str], tmp_path: Path, removed_policy: str, expected_count: int
    ) -> None:
        task_payloads(cli, scanned, "mark", "failed", "--all", "--report", "details")
        (tmp_path / "src/a.py").write_text("changed")
        task_payloads(cli, scanned, "scan", "--all")
        path = tmp_path / "depmesh.toml"
        original = path.read_text()
        path.write_text(original.partition(f"[policies.{removed_policy}]")[0])
        current = task_payloads(cli, scanned, "query")
        obsolete = task_payloads(cli, scanned, "query", "--obsolete")

        for expected in [expected_count, 0]:
            assert task_payloads(cli, scanned, "delete-unconfigured") == [
                {"type": "task_delete", "tasks_removed": expected, "content": None}
            ]

        path.write_text(original)
        assert task_payloads(cli, scanned, "query") == current
        assert task_payloads(cli, scanned, "query", "--obsolete") == obsolete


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
                cli, [*options, "--config", str(root / "depmesh.toml"), "tasks", "scan", "--all"]
            )
            assert result.exit_code == 0, result.stdout
            (summary,) = cell_payloads(json_lines(result.stdout))
            assert summary["statuses"] == {"pending": 2}
            assert summary["tasks_removed"] == 0
            created = summary["tasks_created"]
            assert isinstance(created, int)
            return created

        for root in (first, second):
            write_project(root)
            with (root / "depmesh.toml").open("a", encoding="utf-8") as config:
                config.write(f'\n[policies.audit]\nrelation = "tests"\n{POLICY_STATUSES}\n')
            assert scan(root) == 2

        shared = ToolCache(root=cache).global_entry().unwrap()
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

    def test_usage_examples_match_the_configuration_fixture(self, cli: click.Command, tmp_path: Path) -> None:
        configuration = read_skill_fixture(SkillDocument.configuration)
        examples = re.findall(r"```toml\n(.*?)\n```", configuration, re.DOTALL)
        policies = next(example for example in examples if "[policies.strict_consistency]" in example)
        path = tmp_path / "depmesh.toml"
        path.write_text(f"{examples[0]}\n{policies}\n", encoding="utf-8")
        touch(tmp_path / "src/app.py")
        touch(tmp_path / "specs/python.md")
        usage = read_skill_fixture(SkillDocument.usage)
        blocks = re.findall(r"```jsonl\n(.*?)\n```", usage, re.DOTALL)
        records = [json.loads(line) for block in blocks for line in block.splitlines()]
        (expected,) = [record for record in records if record["type"] == "task_scan"]
        del expected["id"]

        task_options = ["--config", str(path), "--cache-dir", str(tmp_path / "cache")]
        options = [*task_options, "-p", "automation"]
        for kind, arguments in [
            ("relation", ["relations"]),
            ("fileset_member", ["filesets", "members", "production"]),
            ("policy", ["policies", "strict_consistency"]),
        ]:
            (expected_listing,) = [record for record in records if record["type"] == kind]
            del expected_listing["id"]
            listing = CliRunner().invoke(cli, [*options, *arguments])
            assert listing.exit_code == 0, listing.stdout
            assert cell_payloads(json_lines(listing.stdout)) == [expected_listing]

        result = CliRunner().invoke(cli, [*options, "tasks", "scan", "strict_consistency"])

        assert result.exit_code == 0, result.stdout
        assert cell_payloads(json_lines(result.stdout)) == [expected]

        (expected_summary,) = [
            record
            for record in records
            if record["type"] == "task_summary" and record["policies"][0]["policy"] == "strict_consistency"
        ]
        del expected_summary["id"]
        summary = CliRunner().invoke(
            cli,
            [
                *options,
                "tasks",
                "summary",
                "strict_consistency",
                "--status",
                "pending",
            ],
        )
        assert summary.exit_code == 0, summary.stdout
        assert cell_payloads(json_lines(summary.stdout)) == [expected_summary]

        (expected_task,) = [record for record in records if record["type"] == "task"]
        del expected_task["id"]
        queried = CliRunner().invoke(
            cli,
            [
                *options,
                "tasks",
                "query",
                "strict_consistency",
                "--status",
                "pending",
                "--limit",
                "1",
            ],
        )

        assert queried.exit_code == 0, queried.stdout
        assert cell_payloads(json_lines(queried.stdout)) == [expected_task]

        (expected_mark,) = [record for record in records if record["type"] == "task_mark"]
        del expected_mark["id"]
        marked = CliRunner().invoke(
            cli,
            [
                *options,
                "tasks",
                "mark",
                "failed",
                "--task",
                str(expected_task["task_id"]),
                "--status",
                "pending",
                "--report",
                "Missing validation",
            ],
        )
        assert marked.exit_code == 0, marked.stdout
        assert cell_payloads(json_lines(marked.stdout)) == [expected_mark]

        (expected_delete,) = [record for record in records if record["type"] == "task_delete"]
        del expected_delete["id"]
        (tmp_path / "src/app.py").write_text("changed")
        selected = ["strict_consistency"]
        task_payloads(cli, task_options, "scan", *selected)
        assert task_payloads(cli, task_options, "delete", "--obsolete", *selected) == [expected_delete]
        assert task_payloads(cli, task_options, "query", "--obsolete", *selected) == []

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
    @pytest.mark.parametrize("explicit", [False, True])
    @pytest.mark.parametrize("dangling", [False, True])
    def test_preserves_existing_config_symlink_and_target(
        self, cli: click.Command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, explicit: bool, dangling: bool
    ) -> None:
        target = tmp_path / "shared.toml"
        if not dangling:
            target.write_text("version = 3\n", encoding="utf-8")
        config_path = tmp_path / "depmesh.toml"
        config_path.symlink_to(target)
        monkeypatch.chdir(tmp_path)
        arguments = ["--config", str(config_path)] if explicit else []

        result = CliRunner().invoke(cli, [*arguments, "-p", "automation", "init"])

        assert result.exit_code == 2, result.stdout
        assert not result.stderr
        (error,) = cell_payloads(json_lines(result.stdout))
        assert (error["code"], error["path"]) == ("config_already_exists", str(config_path))
        assert not project_config.is_set()
        assert config_path.readlink() == target
        if dangling:
            assert not target.exists()
        else:
            assert target.read_text(encoding="utf-8") == "version = 3\n"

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
        assert "# [statuses]" in config.splitlines()
        assert "# [policies.conformance]" in config.splitlines()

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
