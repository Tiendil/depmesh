from __future__ import annotations

import importlib.resources
from datetime import timedelta
from pathlib import Path

import pytest
from llm_tool_cli.config import load_config
from llm_tool_cli.config.errors import ValidationFailed
from llm_tool_cli.core.errors import EnvironmentError

from depmesh.discovery import errors as discovery_errors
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
from depmesh.filesets import CommandSelection, FilesetCache
from depmesh.filesets import errors as fileset_errors
from depmesh.filesets import fileset_cache
from depmesh.filesets.entities import BindingName, FilesetName
from depmesh.filesets.tests.make import reference
from depmesh.policies import errors as policy_errors
from depmesh.policies.entities import (
    DEFAULT_PROCESSOR_PROMPT_TEMPLATE,
    PENDING,
    ActionRequestConfig,
    EndpointMatch,
    PolicyDescription,
    PolicyName,
    ProcessorName,
    TaskStatus,
)
from depmesh.policies.tests.make import STATUS_DEFINITIONS, STATUS_FIELDS, make_policy
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace


class TestLoadConfig:
    @pytest.mark.parametrize("selection", ["a[identity=$N] | a[identity=$N?]", "a[identity=$N?] | a[identity=$N]"])
    def test_rejects_duplicate_identity_selectors_in_fileset(self, tmp_path: Path, selection: str) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(f'version = 3\n[filesets]\na = "@/a"\nselected = "{selection}"\n', encoding="utf-8")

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
            f"""version = 3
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


class TestValidateDeclarations:
    @pytest.mark.parametrize(
        "descriptor", [{"command": ["tool"]}, {"git": "diff", "revision": "main"}, {"git": "untracked"}]
    )
    def test_external_sources_supply_no_property_bindings(self, descriptor: dict[str, object]) -> None:
        filesets = {"changed": {**descriptor, "properties": {"module": "{module}"}}}
        config = Config.model_validate({"version": 3, "filesets": filesets})

        assert validate_declarations(config).unwrap_err() == [
            fileset_errors.InvalidTemplateBinding(
                scope=("fileset `changed`", "property `module`"),
                binding=BindingName("module"),
                reason="is not supplied by the selection",
            )
        ]

    def test_accepts_valid_configuration(self) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {"docs": "@/docs/*.md", "guide": "docs"},
                "relations": {"links": {"reverse_id": "linked_by", "rules": ["guide => docs"]}},
            }
        )

        assert validate_declarations(config).unwrap() is None

    def test_reports_all_catalog_errors_before_invalid_relations(self, tmp_path: Path) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text(
            """version = 3
[filesets]
z = "unknown"
a = { files = "@/a.md", properties = { label = "{unknown}" } }
[relations.links]
reverse_id = "links"
""",
            encoding="utf-8",
        )
        config = load_config(path, Config).unwrap()

        assert validate_declarations(config).unwrap_err() == [
            fileset_errors.UnknownFileset(scope=("fileset `z`",), fileset=FilesetName("unknown")),
            fileset_errors.InvalidTemplateBinding(
                scope=("fileset `a`", "property `label`"),
                binding=BindingName("unknown"),
                reason="is not supplied by the selection",
            ),
        ]

    @pytest.mark.parametrize(
        ("filesets", "error_type"),
        [
            ({"a": "b", "b": "a"}, fileset_errors.CircularFilesetReference),
            (
                {"a": {"files": "@/a.md", "properties": {"module": "a"}}, "b": 'a | *[module="a"]'},
                fileset_errors.InvalidSelection,
            ),
        ],
    )
    def test_rejects_invalid_fileset_declarations(self, filesets: object, error_type: type[EnvironmentError]) -> None:
        config = Config.model_validate({"version": 3, "filesets": filesets})

        assert validate_declarations(config).is_err(error_type)

    @pytest.mark.parametrize(
        ("relations", "duplicate"),
        [
            ({"links": {"reverse_id": "linked_by"}, "test_for": {"reverse_id": "test_for"}}, "test_for"),
            ({"test_for": {"reverse_id": "tests"}, "tests": {"reverse_id": "test"}}, "tests"),
        ],
    )
    def test_reports_duplicate_direction_before_duplicate_selectors(self, relations: object, duplicate: str) -> None:
        config = Config.model_validate(
            {"version": 3, "relations": relations, "filesets": {"first": "@/a", "second": "@/a"}}
        )

        assert validate_declarations(config).unwrap_err() == [
            discovery_errors.DuplicateRelationId(scope=(f"relation `{duplicate}`",), relation=RelationId(duplicate))
        ]

    @pytest.mark.parametrize(
        ("rule", "error_type"),
        [
            ("a => unknown", fileset_errors.UnknownFileset),
            ("a | @/src/*.md => a", fileset_errors.InvalidSelection),
            ('a => a - glob("@/a.md")', fileset_errors.InvalidSelection),
            ('exact("@/a.md") => a', fileset_errors.InvalidSelection),
            ('*[module="@/a.md"] => a', fileset_errors.InvalidSelection),
            ('a => *[module in ["a", "@/a.md"]]', fileset_errors.InvalidSelection),
            ("*[module=$M] => a", discovery_errors.RuleBindingsMismatch),
            ("a => *[module=$M]", discovery_errors.RuleBindingsMismatch),
            ('*[unknown="x"] => a', fileset_errors.UnknownProperty),
        ],
    )
    def test_rejects_invalid_rules(self, rule: str, error_type: type[EnvironmentError]) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "relations": {"tested_by": {"reverse_id": "tests", "rules": [rule]}},
                "filesets": {"a": {"files": "@/a.md", "properties": {"module": "a"}}},
            }
        )

        assert validate_declarations(config).is_err(error_type)

    def test_rejects_policy_referencing_an_undeclared_relation(self) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "statuses": STATUS_DEFINITIONS,
                "policies": {"audit": {"relation": "unknown", **STATUS_FIELDS}},
            }
        )

        assert validate_declarations(config).unwrap_err() == [
            policy_errors.UnknownRelation(scope=("policy `audit`",), relation=RelationId("unknown")),
        ]

    def test_rejects_an_undeclared_status_even_if_no_processor_uses_it(self) -> None:
        policy = {"relation": "links", **STATUS_FIELDS, "statuses": ["passed", "failed", "pending", "manual"]}
        config = Config.model_validate(
            {
                "version": 3,
                "relations": {"links": {"reverse_id": "linked_by"}},
                "statuses": STATUS_DEFINITIONS,
                "policies": {"audit": policy},
            }
        )

        assert validate_declarations(config).unwrap_err() == [
            policy_errors.UnknownPolicyStatus(scope=("policy `audit`",), status=TaskStatus("manual")),
        ]

    def test_rejects_policy_referencing_an_undeclared_fileset(self) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "relations": {"links": {"reverse_id": "linked_by"}},
                "statuses": STATUS_DEFINITIONS,
                "policies": {"audit": {"relation": "links", "files": "changes", **STATUS_FIELDS}},
            }
        )

        assert validate_declarations(config).unwrap_err() == [
            policy_errors.UnknownPolicyFileset(scope=("policy `audit`",), fileset=FilesetName("changes")),
        ]

    def test_validates_relations_before_policy_references(self) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "relations": {"links": {"reverse_id": "links"}},
                "policies": {"audit": {"relation": "unknown", **STATUS_FIELDS}},
            }
        )

        assert validate_declarations(config).unwrap_err() == [
            discovery_errors.DuplicateRelationId(scope=("relation `links`",), relation=RelationId("links")),
        ]

    @pytest.mark.parametrize(
        ("second", "error_type"),
        [("@/a", fileset_errors.DuplicatePhysicalSelector), ("@/b", fileset_errors.RepeatedFixedGroup)],
    )
    def test_checks_duplicate_selectors_before_repeated_groups(
        self, second: str, error_type: type[EnvironmentError]
    ) -> None:
        config = Config.model_validate(
            {"version": 3, "filesets": {"a": "@/a", "b": second, "first": "a | b", "second": "b | a"}}
        )

        assert validate_declarations(config).is_err(error_type)


class TestConstructWorkspace:
    def test_loads_minimal_configuration(self, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text("version = 3\n", encoding="utf-8")

        config = load_config(config_path, Config).unwrap()
        validate_declarations(config).unwrap()
        compiled_workspace = construct_workspace(config)

        assert not compiled_workspace.relations
        assert not compiled_workspace.catalog.definitions
        assert compiled_workspace.statuses == {}
        assert compiled_workspace.policies == {}
        assert compiled_workspace.obsolete_pending_retention == timedelta(days=1)
        assert compiled_workspace.jobs == 1
        assert compiled_workspace.processor_prompt_template == DEFAULT_PROCESSOR_PROMPT_TEMPLATE

    def test_preserves_the_project_processor_prompt_template(self, tmp_path: Path) -> None:
        path = tmp_path / "depmesh.toml"
        template = "  {{literal}} {batch}\n{prompt}\n{prompt}  "
        path.write_text(f'version = 3\nprocessor_prompt_template = """{template}"""\n', encoding="utf-8")

        config = load_config(path, Config).unwrap()

        assert construct_workspace(config).processor_prompt_template == template

    @pytest.mark.parametrize("jobs", [1, 20])
    def test_preserves_configured_job_count(self, jobs: int) -> None:
        config = Config.model_validate({"version": 3, "jobs": jobs})

        assert construct_workspace(config).jobs == jobs

    @pytest.mark.parametrize(
        ("duration", "expected"),
        [("1d12h", timedelta(hours=36)), ("1.5h", timedelta(minutes=90)), ("1us", timedelta(microseconds=1))],
    )
    def test_parses_obsolete_pending_retention(self, tmp_path: Path, duration: str, expected: timedelta) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text(f'version = 3\nobsolete_pending_retention = "{duration}"\n', encoding="utf-8")

        config = load_config(path, Config).unwrap()

        assert construct_workspace(config).obsolete_pending_retention == expected

    def test_preserves_named_fileset_commands_without_executable_lookup(self, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3
[filesets]
Branch_changes2.command = [" ./no such tool ", "--base", "", " main "]
branch_changes2.command = ["./missing"]
""",
            encoding="utf-8",
        )

        config = load_config(config_path, Config).unwrap()
        validate_declarations(config).unwrap()

        definitions = construct_workspace(config).catalog.definitions
        for name, command in (
            (FilesetName("Branch_changes2"), (" ./no such tool ", "--base", "", " main ")),
            (FilesetName("branch_changes2"), ("./missing",)),
        ):
            assert definitions[name].selection == CommandSelection(command=command)

    def test_preserves_policy_match_modes_and_a_fileset_declared_later(self, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3
[relations.governs]
reverse_id = "governed_by"

[statuses]
pending = "No result yet."
passed = "Passed."
failed = "Failed."

[policies.incremental]
relation = "governs"
statuses = ["passed", "failed", "pending"]
processors.review.kind = "action_request"
processors.review.input = ["pending"]
processors.review.output = ["passed", "failed"]
processors.review.text = "Check {source} against {target}."
files = "changed"
match = "target"

[policies.strict]
relation = "governed_by"
statuses = ["passed", "failed", "pending"]
processors.review.kind = "action_request"
processors.review.input = ["pending"]
processors.review.output = ["passed", "failed"]
processors.review.text = "Check {source} against {target}."
match = "both"

[filesets.changed]
command = ["./missing"]
""",
            encoding="utf-8",
        )

        config = load_config(config_path, Config).unwrap()
        validate_declarations(config).unwrap()
        policies = construct_workspace(config).policies

        incremental = policies[PolicyName("incremental")]
        strict = policies[PolicyName("strict")]
        assert incremental.files == FilesetName("changed")
        assert incremental.match == EndpointMatch.target
        assert strict.files is None
        assert strict.match == EndpointMatch.both

    def test_preserves_named_policies_and_their_relation_directions(self, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3
[statuses]
pending = "No result yet."
passed = "Passed."
failed = "Failed."

[policies.Review_docs2]
relation = "Docs_links"
statuses = ["passed", "failed", "pending"]
processors.review.kind = "action_request"
processors.review.input = ["pending"]
processors.review.output = ["passed", "failed"]
processors.review.text = "Check {source} against {target}."
description = "Check changed lines."

[policies.strict]
relation = "Docs_links"
statuses = ["passed", "failed", "pending"]
processors.review.kind = "action_request"
processors.review.input = ["pending"]
processors.review.output = ["passed", "failed"]
processors.review.text = "Check {source} against {target}."

[policies.review_docs2]
relation = "docs_links"
statuses = ["passed", "failed", "pending"]
processors.review.kind = "action_request"
processors.review.input = ["pending"]
processors.review.output = ["passed", "failed"]
processors.review.text = "Check {source} against {target}."

[relations.docs_links]
reverse_id = "Docs_links"
""",
            encoding="utf-8",
        )

        config = load_config(config_path, Config).unwrap()
        validate_declarations(config).unwrap()

        assert construct_workspace(config).policies == {
            PolicyName("Review_docs2"): make_policy(relation=RelationId("Docs_links")).replace(
                description=PolicyDescription("Check changed lines.")
            ),
            PolicyName("strict"): make_policy(relation=RelationId("Docs_links")),
            PolicyName("review_docs2"): make_policy(relation=RelationId("docs_links")),
        }

    def test_shares_status_definitions_declared_after_independently_ordered_policy_subsets(
        self, tmp_path: Path
    ) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3
[relations.governs]
reverse_id = "governed_by"

[policies.incremental]
relation = "governed_by"
statuses = ["inconsistent", "pending", "consistent"]
processors.review.kind = "action_request"
processors.review.input = ["pending"]
processors.review.output = ["inconsistent", "consistent"]
processors.review.text = "Check {source} against {target}."

[policies.strict]
relation = "governed_by"
statuses = ["consistent", "inconsistent", "pending", "waived"]
processors.review.kind = "action_request"
processors.review.input = ["pending"]
processors.review.output = ["inconsistent", "consistent"]
processors.review.text = "Check {source} against {target}."

[statuses]
pending = "No result."
waived = "Manually waived."
consistent = "No conflict."
inconsistent = " Conflict. "
unused = "Not selected."
""",
            encoding="utf-8",
        )

        config = load_config(config_path, Config).unwrap()
        validate_declarations(config).unwrap()
        compiled = construct_workspace(config)

        assert compiled.statuses == {
            "pending": "No result.",
            "waived": "Manually waived.",
            "consistent": "No conflict.",
            "inconsistent": " Conflict. ",
            "unused": "Not selected.",
        }
        assert compiled.policies[PolicyName("incremental")].statuses == ("inconsistent", "pending", "consistent")
        assert compiled.policies[PolicyName("strict")].statuses == ("consistent", "inconsistent", "pending", "waived")

    def test_compiles_processors_without_executable_lookup_or_execution(self, tmp_path: Path) -> None:
        path = tmp_path / "depmesh.toml"
        path.write_text(
            """version = 3
[relations.governs]
reverse_id = "governed_by"

[statuses]
inconsistent = "Confirmed conflict."
suspected = "Needs review."
pending = "No result yet."
consistent = "No conflict."

[policies.review]
relation = "governs"
statuses = ["inconsistent", "suspected", "pending", "consistent"]

[policies.review.processors.validate]
kind = "command"
command = ["./missing", "--strict"]
input = ["pending"]
output = ["consistent", "suspected"]
batch_by = "target"
max_batch_size = 5

[policies.review.processors.review]
kind = "codex_cli"
prompt = "Verify the evidence."
input = ["suspected"]
output = ["consistent", "inconsistent"]

[policies.review.processors.resolve]
kind = "action_request"
text = "Review {report} against {target}."
input = ["inconsistent"]
output = ["pending", "consistent"]
""",
            encoding="utf-8",
        )

        config = load_config(path, Config).unwrap()
        validate_declarations(config).unwrap()
        policy = construct_workspace(config).policies[PolicyName("review")]

        assert policy.processor_for(TaskStatus("pending")) == policy.processors[ProcessorName("validate")]
        assert policy.processor_for(TaskStatus("suspected")) == policy.processors[ProcessorName("review")]
        assert policy.processor_for(TaskStatus("inconsistent")) == policy.processors[ProcessorName("resolve")]
        assert policy.processor_for(TaskStatus("consistent")) is None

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
            """version = 3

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
        validate_declarations(config).unwrap()
        with workspace.scope(construct_workspace(config)), fileset_cache.scope(FilesetCache()):
            compiled_workspace = workspace.get()
            result = query_fileset_dependencies(
                compiled_workspace.relations, ArtifactId(query), relation_ids=None, cwd=None
            ).unwrap()

        assert result.dependencies == (
            Dependency(relation=RelationId(relation), artifact=ArtifactId(expected), state=FileState.present),
        )

    def test_includes_direction_descriptions(self, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3
[relations.governs]
reverse_id = "governed_by"
description = "Artifacts governed by the specification."
reverse_description = "Specifications for the artifact."
""",
            encoding="utf-8",
        )

        config = load_config(config_path, Config).unwrap()
        validate_declarations(config).unwrap()
        compiled_workspace = construct_workspace(config)

        assert compiled_workspace.directions_by_id == {
            "governed_by": RelationDirection(
                id=RelationId("governed_by"), description=RelationDescription("Specifications for the artifact.")
            ),
            "governs": RelationDirection(
                id=RelationId("governs"), description=RelationDescription("Artifacts governed by the specification.")
            ),
        }

    def test_preserves_forward_prerequisite_references_per_policy(self, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        config_path.write_text(
            """version = 3
[relations.governs]
reverse_id = "governed_by"
[relations.tests]
reverse_id = "tested_by"

[statuses]
pending = "No result yet."
passed = "Passed."
failed = "Failed."

[policies.coverage]
relation = "tested_by"
statuses = ["passed", "failed", "pending"]
processors.review.kind = "action_request"
processors.review.input = ["pending"]
processors.review.output = ["passed", "failed"]
processors.review.text = "Check {source} against {target}."
prerequisites = ["Review_docs2", "review_docs2"]

[policies.review_docs2]
relation = "governs"
statuses = ["passed", "failed", "pending"]
processors.review.kind = "action_request"
processors.review.input = ["pending"]
processors.review.output = ["passed", "failed"]
processors.review.text = "Check {source} against {target}."

[policies.Review_docs2]
relation = "governed_by"
statuses = ["passed", "failed", "pending"]
processors.review.kind = "action_request"
processors.review.input = ["pending"]
processors.review.output = ["passed", "failed"]
processors.review.text = "Check {source} against {target}."
""",
            encoding="utf-8",
        )

        config = load_config(config_path, Config).unwrap()
        validate_declarations(config).unwrap()
        policies = construct_workspace(config).policies

        assert set(policies[PolicyName("coverage")].prerequisites) == {"Review_docs2", "review_docs2"}
        assert not policies[PolicyName("review_docs2")].prerequisites
        assert not policies[PolicyName("Review_docs2")].prerequisites


def read_base_config_fixture() -> str:
    return (
        importlib.resources.files("depmesh.workspace")
        .joinpath("fixtures", "base_config.toml")
        .read_text(encoding="utf-8")
    )


class TestBaseConfigFixture:
    def test_content(self) -> None:
        text = read_base_config_fixture()

        assert text.startswith("version = 3\n")
        assert "[relations.governs]" in text
        assert 'reverse_id = "governed_by"' in text

    def test_uncommented_examples_compile(self, tmp_path: Path) -> None:
        config_path = tmp_path / "depmesh.toml"
        lines = read_base_config_fixture().splitlines()
        config_path.write_text("\n".join(line.removeprefix("# ") for line in lines), encoding="utf-8")

        config = load_config(config_path, Config).unwrap()
        validate_declarations(config).unwrap()
        compiled_workspace = construct_workspace(config)

        (relation,) = compiled_workspace.relations
        assert relation.id == "governs"
        policy = compiled_workspace.policies[PolicyName("conformance")]
        assert policy.relation == relation.reverse_id
        processor = policy.processor_for(PENDING)
        assert isinstance(processor, ActionRequestConfig)
        assert processor.output == ("passed", "failed")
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
        validate_declarations(config).unwrap()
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
