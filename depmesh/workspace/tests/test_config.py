from __future__ import annotations

import importlib.resources
from pathlib import Path

import pytest
from llm_tool_cli.config import load_config

from depmesh.discovery.query import query_fileset_dependencies
from depmesh.domain.entities import (
    ArtifactId,
    Dependency,
    FileState,
    RelationDescription,
    RelationDirection,
    RelationId,
)
from depmesh.filesets import FilesetDiscovery
from depmesh.workspace import Config, construct_workspace, workspace


class TestConstructWorkspace:
    def test_loads_minimal_configuration(self, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text("version = 2\n", encoding="utf-8")

        config = load_config(config_path, Config).unwrap()
        compiled_workspace = construct_workspace(config)

        assert not compiled_workspace.relations
        assert not compiled_workspace.rules
        assert not compiled_workspace.catalog.definitions

    @pytest.mark.usefixtures("project_settings")
    @pytest.mark.parametrize(
        ("query", "relation", "expected"),
        [
            ("@/src/core/main.py", "governed_by", "@/specs/core.md "),
            ("@/specs/core.md ", "governs", "@/src/core/main.py"),
        ],
    )
    def test_compiles_toml_for_bidirectional_query(
        self, tmp_path: Path, query: str, relation: str, expected: str
    ) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 2

[[relations]]
id = "governed_by"
reverse_id = "governs"
description = "Specifications for the artifact."
reverse_description = "Artifacts governed by the specification."

[filesets]
"spec.core" = "@/specs//core.md "
selected_specs = { intersection = [
  "spec.core",
  { fileset = "specs", properties = { ref = "@/specs/a/../core.md ", state = ["  ", "pub"], mark = "$$draft " } },
] }
python = { glob = "@/src/**/*.py" }
production = { difference = ["python", { glob = "@/src/**/tests/*.py" }] }

[filesets.module_sources]
files = { intersection = ["production", { glob = "@/src/{*module}/**/*.py" }] }
properties = { module = "{module}" }

[filesets.specs]
files = { glob = "@/specs/{*module}.md " }
properties = { module = "{module}", ref = "@/specs/{module}.md ", state = "  ", mark = '$draft ' }

[[rules]]
relation = "governed_by"
source = { fileset = "module_sources", properties = { module = "$M" } }
target = { intersection = ["selected_specs", { fileset = "specs", properties = { module = "$M?" } }] }
""",
            encoding="utf-8",
        )
        for relative_path in ("src/core/main.py", "src/core/tests/unit.py", "src/other/main.py", "specs/core.md "):
            path = tmp_path / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

        config = load_config(config_path, Config).unwrap()
        with workspace.scope(construct_workspace(config)):
            compiled_workspace = workspace.get()
            result = query_fileset_dependencies(
                FilesetDiscovery(),
                compiled_workspace.relations,
                compiled_workspace.rules,
                ArtifactId(query),
            ).unwrap()

        assert result.dependencies == (
            Dependency(relation=RelationId(relation), artifact=ArtifactId(expected), state=FileState.present),
        )

    def test_includes_direction_descriptions(self, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 2
[[relations]]
id = "governed_by"
reverse_id = "governs"
description = "Specifications for the artifact."
reverse_description = "Artifacts governed by the specification."
""",
            encoding="utf-8",
        )

        config = load_config(config_path, Config).unwrap()
        compiled_workspace = construct_workspace(config)

        assert compiled_workspace.directions_by_id == {
            "governed_by": RelationDirection(
                id=RelationId("governed_by"), description=RelationDescription("Specifications for the artifact.")
            ),
            "governs": RelationDirection(
                id=RelationId("governs"), description=RelationDescription("Artifacts governed by the specification.")
            ),
        }


def read_base_config_fixture() -> str:
    return (
        importlib.resources.files("depmesh.workspace")
        .joinpath("fixtures", "base_config.toml")
        .read_text(encoding="utf-8")
    )


class TestBaseConfigFixture:
    def test_content(self) -> None:
        text = read_base_config_fixture()

        assert text.startswith("version = 2\n")
        assert 'id = "governed_by"' in text
        assert 'reverse_id = "governs"' in text

    def test_valid_config(self, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(read_base_config_fixture(), encoding="utf-8")

        config = load_config(config_path, Config).unwrap()
        compiled_workspace = construct_workspace(config)

        assert tuple(compiled_workspace.directions_by_id) == ("governed_by", "governs")
        assert compiled_workspace.rules == ()
        assert compiled_workspace.catalog.definitions == {}
