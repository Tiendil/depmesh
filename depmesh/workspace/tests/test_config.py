from __future__ import annotations

import importlib.resources
from pathlib import Path

import pytest
from llm_tool_cli.config import load_config
from llm_tool_cli.config.errors import ValidationFailed

from depmesh.discovery.entities import Rule, RuleExpressionText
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
from depmesh.filesets.tests.make import reference
from depmesh.workspace import Config, construct_workspace, workspace


class TestLoadConfig:
    @pytest.mark.parametrize("selection", ["a[identity=$N] | a[identity=$N?]", "a[identity=$N?] | a[identity=$N]"])
    def test_rejects_duplicate_identity_selectors_in_fileset(self, tmp_path: Path, selection: str) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(f'version = 2\n[filesets]\na = "@/a"\nselected = "{selection}"\n', encoding="utf-8")

        (error,) = load_config(config_path, Config).unwrap_err()

        assert isinstance(error, ValidationFailed)
        assert "filesets.selected.files" in error.reason
        assert "duplicate union operands at union[0] and union[1]" in error.reason

    @pytest.mark.parametrize("scope", ["a", "*"])
    @pytest.mark.parametrize(
        ("expression", "endpoint"),
        [
            ("{scope}[identity=$N] | {scope}[identity=$N?] => a[identity=$N]", "source"),
            ("{scope}[identity=$N?] | {scope}[identity=$N] => a[identity=$N]", "source"),
            ("a[identity=$N] => {scope}[identity=$N] | {scope}[identity=$N?]", "target"),
            ("a[identity=$N] => {scope}[identity=$N?] | {scope}[identity=$N]", "target"),
        ],
    )
    def test_rejects_duplicate_identity_selectors_in_rule(
        self, tmp_path: Path, scope: str, expression: str, endpoint: str
    ) -> None:
        rule = expression.format(scope=scope)
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            f"""version = 2
[filesets]
a = "@/a"
[relations.links]
reverse_id = "linked_by"
rules = ["{rule}"]
""",
            encoding="utf-8",
        )

        (error,) = load_config(config_path, Config).unwrap_err()

        assert isinstance(error, ValidationFailed)
        assert f"rule `{rule}` > {endpoint} selection" in error.reason
        assert "duplicate union operands at union[0] and union[1]" in error.reason


class TestConstructWorkspace:
    def test_loads_minimal_configuration(self, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text("version = 2\n", encoding="utf-8")

        config = load_config(config_path, Config).unwrap()
        compiled_workspace = construct_workspace(config)

        assert not compiled_workspace.relations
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

[relations.governs]
reverse_id = "governed_by"
description = "Artifacts governed by the specification."
reverse_description = "Specifications for the artifact."
rules = [
    '''
      selected_specs & specs[module=$M?]
      => module_sources[module=$M]
    ''',
]

[filesets]
"spec.core" = '"@/specs//core.md "'
selected_specs = '''
  spec.core
  & specs[ref="@/specs/a/../core.md ", state in ["  ", "pub"], mark="$draft "]
'''
python = "@/src/**/*.py"
production = "python - @/src/**/tests/*.py"

[filesets.module_sources]
files = "production & @/src/{*module}/**/*.py"
properties = { module = "{module}" }

[filesets.specs]
files = '"@/specs/{*module}.md "'
properties = { module = "{module}", ref = "@/specs/{module}.md ", state = "  ", mark = '$draft ' }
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
                ArtifactId(query),
            ).unwrap()

        assert result.dependencies == (
            Dependency(relation=RelationId(relation), artifact=ArtifactId(expected), state=FileState.present),
        )

    def test_includes_direction_descriptions(self, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 2
[relations.governs]
reverse_id = "governed_by"
description = "Artifacts governed by the specification."
reverse_description = "Specifications for the artifact."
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
        assert "[relations.governs]" in text
        assert 'reverse_id = "governed_by"' in text

    def test_uncommented_examples_compile(self, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        lines = read_base_config_fixture().splitlines()
        config_path.write_text("\n".join(line.removeprefix("# ") for line in lines), encoding="utf-8")

        compiled_workspace = construct_workspace(load_config(config_path, Config).unwrap())

        (relation,) = compiled_workspace.relations
        assert relation.id == "governs"
        assert relation.rules == (
            Rule(
                expression=RuleExpressionText("readme_spec => readme"),
                source=reference("readme_spec"),
                target=reference("readme"),
            ),
            Rule(
                expression=RuleExpressionText("python_spec => python_files"),
                source=reference("python_spec"),
                target=reference("python_files"),
            ),
        )

    def test_valid_config(self, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(read_base_config_fixture(), encoding="utf-8")

        config = load_config(config_path, Config).unwrap()
        compiled_workspace = construct_workspace(config)

        assert compiled_workspace.directions_by_id == {
            "governs": RelationDirection(
                id=RelationId("governs"), description=RelationDescription("Artifacts governed by the specification.")
            ),
            "governed_by": RelationDirection(
                id=RelationId("governed_by"),
                description=RelationDescription("Specifications that apply to the artifact."),
            ),
        }
        (relation,) = compiled_workspace.relations
        assert relation.rules == ()
        assert compiled_workspace.catalog.definitions == {}
