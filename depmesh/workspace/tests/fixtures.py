import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from llm_tool_cli.config import load_config
from llm_tool_cli.config.project import ProjectConfig, project_config
from llm_tool_cli.paths import PathInput, ProjectConfigPath

from depmesh.filesets import FilesetCache, fileset_cache
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace


@pytest.fixture
def project(tmp_path: Path) -> PathInput:
    (tmp_path / "depmesh.toml").write_text(
        """version = 3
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

[checks.documentation]
relation = "docs"
statuses = { passed = "Passed.", failed = "Failed.", pending = "No result yet." }
final_statuses = ["passed", "failed"]

[checks.review]
relation = "docs_for"
statuses = { passed = "Passed.", failed = "Failed.", pending = "No result yet." }
final_statuses = ["passed", "failed"]
modes.default = { files = "changes", policy = "target" }

[checks.coverage]
relation = "tests"
statuses = { passed = "Passed.", failed = "Failed.", pending = "No result yet." }
final_statuses = ["passed", "failed"]
modes.default = { files = "changes", policy = "source" }
modes.feature = { files = "changes", policy = "both" }

[filesets]
readme = "@/README.md"
shared_test = "@/tests/shared.py"

[filesets.code]
files = "@/src/{*module}.py"
properties = { module = "{module}" }

[filesets.named_tests]
files = "@/tests/{*module}.py"
properties = { module = "{module}" }

[filesets.changes]
""" f'command = ["{sys.executable}", "changes.py"]\n',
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
    with (
        project_config.scope(ProjectConfig(config_path=path)),
        workspace.scope(construct_workspace(config)),
        fileset_cache.scope(FilesetCache()),
    ):
        yield
