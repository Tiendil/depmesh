from __future__ import annotations

from datetime import timedelta

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.discovery.entities import Relation, Rule, RuleExpressionText
from depmesh.discovery.tests.make import make_relation
from depmesh.domain.entities import RelationDescription, RelationDirection, RelationId
from depmesh.filesets import (
    CommandSelection,
    ExactPathSelection,
    FilesetSource,
    GitSelection,
    PropertySelection,
    PropertyTemplate,
)
from depmesh.filesets.entities import (
    MISSING,
    BindingName,
    FilesetName,
    GitRevision,
    LiteralConstraint,
    PropertyConstraint,
    PropertyName,
    PropertyValue,
    SelectionLocation,
    SelectionOwner,
    VariableConstraint,
    fileset_owner,
)
from depmesh.filesets.errors import InvalidFilesetExpression, UnknownFilesetArgument
from depmesh.filesets.tests.make import define, exact, make_catalog, reference
from depmesh.policies import errors as policy_errors
from depmesh.policies.entities import (
    DEFAULT_PROCESSOR_PROMPT_TEMPLATE,
    EndpointMatch,
    FilesetExpression,
    JobCount,
    PolicyDescription,
    PolicyName,
    TaskContext,
)
from depmesh.policies.tests.make import STATUS_DEFINITIONS, STATUS_FIELDS, make_policy
from depmesh.workspace.entities import Config, RelationInput, Workspace


class TestRelationInput:
    def test_validate_rules__preserves_the_original_text_with_the_endpoints(self) -> None:
        text = '  "docs"\n    =>    guides  '
        table = RelationInput.model_validate({"reverse_id": "linked_by", "rules": [text]})

        assert table.rules == ((text, reference("docs"), reference("guides")),)

    def test_validate_rules__preserves_each_error_and_its_input_without_an_array_index(self) -> None:
        rules = ["a => b", "a & ) => b", 42, "a => b - )"]
        with pytest.raises(pydantic.ValidationError) as caught:
            RelationInput.model_validate({"reverse_id": "linked_by", "rules": rules})

        source, invalid_type, target = caught.value.errors()
        assert source["loc"] == invalid_type["loc"] == target["loc"] == ("rules",)
        assert source["input"] == "a & ) => b"
        assert "rule `a & ) => b` > source selection at line 1, column 5" in source["msg"]
        assert invalid_type["input"] == 42
        assert invalid_type["type"] == "string_type"
        assert target["input"] == "a => b - )"
        assert "rule `a => b - )` > target selection at line 1, column 10" in target["msg"]

    def test_validate_rules__rejects_a_single_string_in_place_of_an_array(self) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            RelationInput.model_validate({"reverse_id": "linked_by", "rules": "a => b"})

        (error,) = caught.value.errors()
        assert error["loc"] == ("rules",)
        assert error["input"] == "a => b"

    def test_to_relation__compiles_rules_under_the_named_relation(self) -> None:
        text = '  "docs"\n    =>    guides  '
        table = RelationInput.model_validate(
            {
                "reverse_id": "linked_by",
                "description": "  Links to other documents. ",
                "reverse_description": "  ",
                "rules": [text, "guides => examples"],
            }
        )

        assert table.to_relation(RelationId("links")) == Relation(
            id=RelationId("links"),
            reverse_id=RelationId("linked_by"),
            description=RelationDescription("  Links to other documents. "),
            reverse_description=RelationDescription("  "),
            rules=(
                Rule(expression=RuleExpressionText(text), source=reference("docs"), target=reference("guides")),
                Rule(
                    expression=RuleExpressionText("guides => examples"),
                    source=reference("guides"),
                    target=reference("examples"),
                ),
            ),
        )

    def test_to_relation__allows_omitted_descriptions_and_rules(self) -> None:
        table = RelationInput.model_validate({"reverse_id": "linked_by"})

        assert table.rules == ()
        assert table.to_relation(RelationId("links")) == Relation(
            id=RelationId("links"),
            reverse_id=RelationId("linked_by"),
            description=None,
            reverse_description=None,
            rules=(),
        )


class TestParseFileset:
    @pytest.mark.parametrize(
        ("descriptor", "fields"),
        [
            ({"files": "@/a", "command": ["tool"]}, ["files"]),
            ({"files": "@/a", "git": "untracked"}, ["files"]),
            ({"files": "@/a", "git": "diff", "revision": "main"}, ["files"]),
            ({"command": ["tool"], "git": "diff", "revision": "HEAD"}, ["git", "revision"]),
            ({"command": ["tool"], "git": "untracked"}, ["git"]),
            ({"files": "@/a", "staged": False}, ["staged"]),
            ({"command": ["tool"], "staged": True}, ["staged"]),
            ({"files": "@/a", "revision": "main"}, ["revision"]),
            ({"command": ["tool"], "revision": "main"}, ["revision"]),
            ({"staged": True}, ["files", "staged"]),
            ({"revision": "HEAD"}, ["files", "revision"]),
            ({"command": ["tool"], "args": []}, ["args"]),
            ({"git_diff": "HEAD"}, ["files", "git_diff"]),
            ({"git_untracked": True}, ["files", "git_untracked"]),
            ({"command": []}, ["command"]),
            ({"git": "diff"}, ["revision"]),
            ({"git": "diff", "revision": "a..b"}, ["revision"]),
            ({"git": "diff", "revision": "HEAD", "staged": "true"}, ["staged"]),
            ({"git": "untracked", "revision": "main", "staged": False}, ["revision", "staged"]),
        ],
    )
    def test_reports_only_the_invalid_source_fields(self, descriptor: dict[str, object], fields: list[str]) -> None:
        with pytest.raises(pydantic.ValidationError) as failure:
            Config.model_validate({"version": 3, "filesets": {"changed": descriptor}})

        assert [issue["loc"] for issue in failure.value.errors()] == [
            ("filesets", "changed", field) for field in fields
        ]

    def test_preserves_the_invalid_command_argument_index(self) -> None:
        with pytest.raises(pydantic.ValidationError) as failure:
            Config.model_validate({"version": 3, "filesets": {"changed": {"command": ["tool", False]}}})

        (error,) = failure.value.errors()
        assert error["loc"] == ("filesets", "changed", "command", 1)

    @pytest.mark.parametrize("operation", ["", "status", "Diff", "untracked ", True, 1, None, ["diff"]])
    def test_requires_a_supported_git_operation(self, operation: object) -> None:
        with pytest.raises(pydantic.ValidationError) as failure:
            Config.model_validate({"version": 3, "filesets": {"changed": {"git": operation}}})

        (error,) = failure.value.errors()
        assert error["loc"] == ("filesets", "changed", "git")
        assert error["input"] == operation
        assert "diff" in error["msg"]
        assert "untracked" in error["msg"]


class TestCompileFilesets:
    @pytest.mark.parametrize(
        ("descriptor", "expected"),
        [
            ({"command": ["tool"]}, CommandSelection(command=("tool",))),
            ({"git": "diff", "revision": "main"}, GitSelection.diff(GitRevision("main"), staged=False)),
            ({"git": "untracked"}, GitSelection.untracked()),
        ],
    )
    def test_preserves_source_parameters_and_property_templates(
        self, descriptor: dict[str, object], expected: FilesetSource
    ) -> None:
        filesets = {"v2.Changes-": {**descriptor, "properties": {"kind": "changed"}}}
        config = Config.model_validate({"version": 3, "filesets": filesets})
        definition = config.filesets[FilesetName("v2.Changes-")]

        assert definition.selection == expected
        assert definition.properties == {"kind": PropertyTemplate("changed")}


class TestConfig:
    @pytest.mark.parametrize("extra", [{}, {"journal": {}}])
    def test_model_validate__defaults_to_no_journal_command(self, extra: dict[str, object]) -> None:
        config = Config.model_validate({"version": 3, **extra})

        assert config.journal.cmd is None

    def test_model_validate__preserves_journal_command_arguments_and_references(self) -> None:
        command = ["tool", "two words", "$actor_id", "$timestamp", "$content"]
        config = Config.model_validate({"version": 3, "journal": {"cmd": command}})

        assert config.journal.cmd == tuple(command)

    @pytest.mark.parametrize("journal", [{"cmd": []}, {"cmd": "tool"}, {"cmd": ["tool", "$bad name"]}, {"other": 1}])
    def test_model_validate__rejects_invalid_journal_configuration(self, journal: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 3, "journal": journal})

        (error,) = caught.value.errors()
        assert error["loc"][:2] == ("journal", *journal)

    @pytest.mark.parametrize("value", [None, True, False, 0, -1, 1.5, 2.0, "2"])
    def test_model_validate__requires_a_positive_integer_for_jobs(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 3, "jobs": value})

        (error,) = caught.value.errors()
        assert error["loc"] == ("jobs",)

    @pytest.mark.parametrize("value", [None, 1, True, "1", "0s", "1ns", "P1D", "12:00:00"])
    def test_model_validate__rejects_invalid_retention_durations(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 3, "obsolete_pending_retention": value})

        (error,) = caught.value.errors()
        assert error["loc"] == ("obsolete_pending_retention",)

    @pytest.mark.parametrize("template", [None, 1, b"{prompt}", "{prompt", "{task_id}", "{prompt:{unknown}}"])
    def test_model_validate__rejects_invalid_processor_prompt_templates(self, template: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 3, "processor_prompt_template": template})

        (error,) = caught.value.errors()
        assert error["loc"] == ("processor_prompt_template",)

    def test_model_validate__constructs_typed_identifier_keys_and_references(self) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {"docs": {"files": "@/README.md", "properties": {"Doc_kind": "docs"}}},
                "relations": {"Doc_links": {"reverse_id": "linked_by"}},
                "statuses": STATUS_DEFINITIONS,
                "policies": {"Doc_audit": {"relation": "linked_by", **STATUS_FIELDS}},
            }
        )

        (relation,) = config.relations
        (policy,) = config.policies
        (fileset,) = config.filesets
        (prop,) = config.filesets[fileset].properties
        assert isinstance(fileset, FilesetName)
        assert isinstance(relation, RelationId)
        assert isinstance(config.relations[relation].reverse_id, RelationId)
        assert isinstance(policy, PolicyName)
        assert isinstance(config.policies[policy].relation, RelationId)
        assert isinstance(prop, PropertyName)

    def test_model_validate__preserves_exact_status_names_and_descriptions(self) -> None:
        statuses = {"pending": "No result.", "Pending": " Pending ", " pending ": " \n ", " ": "Blank."}

        config = Config.model_validate({"version": 3, "statuses": statuses})

        assert config.statuses == statuses

    @pytest.mark.parametrize("statuses", [None, "pending", ["pending", "done"]])
    def test_model_validate__requires_a_table_of_status_definitions(self, statuses: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 3, "statuses": statuses})

        (error,) = caught.value.errors()
        assert error["loc"] == ("statuses",)

    @pytest.mark.parametrize("name", ["", 42, b"passed"])
    def test_model_validate__requires_nonempty_status_names(self, name: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 3, "statuses": {name: "Done."}})

        (error,) = caught.value.errors()
        assert error["loc"][0] == "statuses"
        assert error["loc"][-1] == "[key]"

    @pytest.mark.parametrize("description", ["", 42, b"raw"])
    def test_model_validate__requires_nonempty_status_descriptions(self, description: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 3, "statuses": {"pending": description}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("statuses", "pending")

    def test_model_validate__requires_explicit_version(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({})

    @pytest.mark.parametrize("version", [True, 1, 2, 3.0, "3", 4])
    def test_model_validate__rejects_other_versions(self, version: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({"version": version})

    def test_model_validate__preserves_fileset_case_and_path_whitespace(self) -> None:
        config = Config.model_validate({"version": 3, "filesets": {"a": "@/a.md", "A": '"@//a.md "'}})

        assert config.filesets[FilesetName("a")].selection == ExactPathSelection(path=ProjectPathId("@/a.md"))
        assert config.filesets[FilesetName("A")].selection == ExactPathSelection(path=ProjectPathId("@/a.md "))

    @pytest.mark.parametrize("name", [" a ", "2.docs", ".docs", "docs.Δ"])
    def test_model_validate__identifies_invalid_fileset_key(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 3, "filesets": {name: "@/a.md"}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("filesets", name, "[key]")

    @pytest.mark.parametrize(
        "filesets",
        [
            {"a": "@/../outside"},
            {"a": "@/src/{*bad-name}.py"},
            {"a": "@/../*.py"},
            {"a": {"glob": "@/src/*.py"}},
            {"a": {"union": ["@/a.md", "@/b.md"]}},
            {"a": {"intersection": ["@/a.md", "@/b.md"]}},
            {"a": {"difference": ["@/a.md", "@/b.md"]}},
            {"a": {"files": {"glob": "@/src/*.py"}}},
            {"a": ["@/a.md"]},
            {"a": {"files": "@/a.md", "unknown": True}},
            {"a": {"files": "@/a.md", "properties": {"identity": "reserved"}}},
            {"a": {"files": "@/a.md", "properties": {" label ": "literal"}}},
            {"a": {"files": "@/a.md", "properties": {"label": 3}}},
            {"a": {"properties": {"label": "literal"}}},
            {"a": {"path": "@/a.md"}},
            {"a": {"pattern": "@/src/*.py"}},
            {"a": "@/a.md", "b": {"fileset": "a"}},
            {"a": {"alternatives": [{"path": "@/a.md"}]}},
            {"a": {"operands": [{"path": "@/a.md"}]}},
            {"a": {"include": {"path": "@/a.md"}, "exclude": {"path": "@/b.md"}}},
        ],
    )
    def test_model_validate__rejects_invalid_filesets(self, filesets: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({"version": 3, "filesets": filesets})

    def test_model_validate__locates_each_invalid_selection_once(self) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate(
                {
                    "version": 3,
                    "filesets": {"docs": {"files": "a | )"}},
                    "relations": {
                        "links": {
                            "reverse_id": "linked_by",
                            "rules": ["a & ) => b", "a => a - )", "\n  a =>\n  b & )"],
                        },
                    },
                }
            )

        assert caught.value.error_count() == 4
        errors = caught.value.errors()
        (fileset,) = [error for error in errors if error["loc"] == ("filesets", "docs", "files")]
        assert "line 1, column 5" in fileset["msg"]
        source, target, multiline = [
            error["msg"] for error in errors if error["loc"] == ("relations", "links", "rules")
        ]
        assert "rule `a & ) => b` > source selection at line 1, column 5" in source
        assert "rule `a => a - )` > target selection at line 1, column 10" in target
        assert "rule `\n  a =>\n  b & )` > target selection at line 3, column 7" in multiline

    def test_model_validate__reports_the_entire_malformed_rule(self) -> None:
        text = '  docs[label="' + "a" * 250 + '"] => )  '
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 3, "relations": {"links": {"reverse_id": "linked_by", "rules": [text]}}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("relations", "links", "rules")
        assert f"rule `{text}` > target selection" in error["msg"]

    @pytest.mark.parametrize(
        "relations",
        [
            [{"id": "test_for", "reverse_id": "tests"}],
            {"test_for": {}},
            {"": {"reverse_id": "tests"}},
            {"2_test_for": {"reverse_id": "tests"}},
            {" test_for ": {"reverse_id": "tests"}},
            {"-test-for": {"reverse_id": "tests"}},
            {"test_for": {"reverse_id": "2_tests"}},
            {"test_for": {"reverse_id": " tests "}},
            {"test_for": {"reverse_id": ""}},
            {"test_for": {"id": "test_for", "reverse_id": "tests"}},
            {"test_for": {"reverse_id": "tests", "unknown": True}},
            {"test_for": {"reverse_id": "tests", "description": ""}},
            {"test_for": {"reverse_id": "tests", "reverse_description": ""}},
            {"test_for": {"reverse_id": "tests", "rules": "[] => []"}},
        ],
    )
    def test_model_validate__rejects_invalid_relations(self, relations: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({"version": 3, "relations": relations})

    @pytest.mark.parametrize(
        ("name", "table"),
        [
            ("file_selectors", {"changed": ["tool"]}),
            ("checks", {"audit": {"relation": "governs", **STATUS_FIELDS}}),
        ],
    )
    def test_model_validate__rejects_removed_tables(self, name: str, table: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 3, name: table})

        (error,) = caught.value.errors()
        assert error["loc"] == (name,)
        assert error["type"] == "extra_forbidden"

    @pytest.mark.parametrize(("name", "value"), [("modes", {"default": {"match": "target"}}), ("policy", "target")])
    def test_model_validate__rejects_removed_policy_fields(self, name: str, value: object) -> None:
        policy = {"relation": "governs", **STATUS_FIELDS, name: value}
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 3, "policies": {"audit": policy}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("policies", "audit", name)
        assert error["type"] == "extra_forbidden"

    @pytest.mark.parametrize(
        "policies",
        [
            [{"relation": "governs", **STATUS_FIELDS}],
            {"2_audit": {"relation": "governs", **STATUS_FIELDS}},
            {"audit": "governs"},
        ],
    )
    def test_model_validate__requires_named_policy_tables(self, policies: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({"version": 3, "policies": policies})

    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("a[module=$M?]", VariableConstraint(name=BindingName("M"), optional=True)),
            ('a[module="  $M?  "]', LiteralConstraint(values=frozenset({PropertyValue("  $M?  ")}))),
            ('a[module in [missing, "  "]]', LiteralConstraint(values=frozenset({MISSING, PropertyValue("  ")}))),
        ],
    )
    def test_model_validate__classifies_property_constraint(self, selector: str, expected: PropertyConstraint) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "relations": {"tested_by": {"reverse_id": "tests", "rules": [f"{selector} => {selector}"]}},
                "filesets": {"a": {"files": "@/a.md", "properties": {"module": "a"}}},
            }
        )

        (relation,) = config.declared_relations
        (rule,) = relation.rules
        assert (
            rule.source
            == rule.target
            == PropertySelection(
                fileset=FilesetName("a"),
                properties={PropertyName("module"): expected},
            )
        )

    @pytest.mark.parametrize(
        "rule",
        [
            {"expression": "a => a"},
            {"relation": "tested_by", "expression": "a => a"},
            {"source": "a", "target": "a"},
            ["a", "a"],
            b"a => a",
            "a -> a",
            "*[module in []] => a",
            "*[module in [$M]] => a[module=$M]",
            "*[module=$invalid-name] => a",
            "a[module=$ M?] => a[module=$M]",
            '*[identity="literal"] => a',
        ],
    )
    def test_model_validate__rejects_invalid_rules(self, rule: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate(
                {
                    "version": 3,
                    "relations": {"tested_by": {"reverse_id": "tests", "rules": [rule]}},
                    "filesets": {"a": {"files": "@/a.md", "properties": {"module": "a"}}},
                }
            )

    @pytest.mark.parametrize("rules", [[], ["[] => []"], [{"relation": "links", "expression": "[] => []"}]])
    def test_model_validate__rejects_top_level_rules(self, rules: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 3, "relations": {"links": {"reverse_id": "linked_by"}}, "rules": rules})

        (error,) = caught.value.errors()
        assert error["loc"] == ("rules",)
        assert error["type"] == "extra_forbidden"

    def test_model_validate__rejects_unknown_top_level_fields(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({"version": 3, "unknown": True})

    def test_catalog__includes_shorthand_and_descriptor_definitions(self) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {
                    "docs": "@/docs.md",
                    "alias": {"files": "docs"},
                    "guide": {"files": "docs", "properties": {"kind": "guide"}},
                },
            }
        )

        assert config.catalog == make_catalog(
            docs=define(exact("@/docs.md")),
            alias=define(reference("docs")),
            guide=define(reference("docs"), kind="guide"),
        )

    def test_declared_relations__keeps_unused_relations_in_declaration_order(self) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "relations": {
                    "tests": {"reverse_id": "tested_by"},
                    "docs": {"reverse_id": "docs_for", "rules": []},
                },
            }
        )

        assert config.declared_relations == (
            make_relation("tests", "tested_by"),
            make_relation("docs", "docs_for"),
        )

    def test_declared_relations__groups_rules_in_declaration_order(self) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {"a": "@/a", "b": "@/b", "c": "@/c"},
                "relations": {
                    "tests": {"reverse_id": "tested_by", "rules": ["b => a", "a => b"]},
                    "unused": {"reverse_id": "unused_by"},
                    "docs": {"reverse_id": "docs_for", "rules": ["a => c"]},
                },
            }
        )

        assert config.declared_relations == (
            make_relation(
                "tests",
                "tested_by",
                rules=(
                    Rule(expression=RuleExpressionText("b => a"), source=reference("b"), target=reference("a")),
                    Rule(expression=RuleExpressionText("a => b"), source=reference("a"), target=reference("b")),
                ),
            ),
            make_relation("unused", "unused_by"),
            make_relation(
                "docs",
                "docs_for",
                rules=(Rule(expression=RuleExpressionText("a => c"), source=reference("a"), target=reference("c")),),
            ),
        )

    def test_selection_roots__locates_definitions_and_both_endpoints_in_declaration_order(self) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "relations": {
                    "links": {"reverse_id": "linked_by", "rules": ["both => a", "z => both"]},
                    "docs": {"reverse_id": "docs_for", "rules": ["a => z"]},
                },
                "filesets": {"z": "@/z", "a": "@/a", "both": "z | a"},
            }
        )

        assert list(config.selection_roots()) == [
            (
                config.filesets[FilesetName("z")].selection,
                SelectionLocation(fileset_owner(FilesetName("z")), steps=()),
            ),
            (
                config.filesets[FilesetName("a")].selection,
                SelectionLocation(fileset_owner(FilesetName("a")), steps=()),
            ),
            (
                config.filesets[FilesetName("both")].selection,
                SelectionLocation(fileset_owner(FilesetName("both")), steps=()),
            ),
            (reference("both"), SelectionLocation(SelectionOwner("rule `both => a` (`links`) > source"), steps=())),
            (reference("a"), SelectionLocation(SelectionOwner("rule `both => a` (`links`) > target"), steps=())),
            (reference("z"), SelectionLocation(SelectionOwner("rule `z => both` (`links`) > source"), steps=())),
            (reference("both"), SelectionLocation(SelectionOwner("rule `z => both` (`links`) > target"), steps=())),
            (reference("a"), SelectionLocation(SelectionOwner("rule `a => z` (`docs`) > source"), steps=())),
            (reference("z"), SelectionLocation(SelectionOwner("rule `a => z` (`docs`) > target"), steps=())),
        ]


class TestWorkspace:
    @pytest.fixture
    def compiled(self) -> Workspace:
        changes = FilesetName("changes")
        return Workspace(
            catalog=make_catalog(changes=define(exact("@/changes"))),
            jobs=JobCount(1),
            obsolete_pending_retention=timedelta(days=1),
            processor_prompt_template=DEFAULT_PROCESSOR_PROMPT_TEMPLATE,
            relations=(
                make_relation("governs", "governed_by"),
                make_relation("tested_by", "tests"),
                make_relation("links", "linked_by"),
                make_relation("owns", "owned_by"),
            ),
            statuses=STATUS_DEFINITIONS,
            policies={
                PolicyName("review"): make_policy(relation=RelationId("governed_by")).replace(
                    files=changes, match=EndpointMatch.source
                ),
                PolicyName("coverage"): make_policy(relation=RelationId("tested_by")),
                PolicyName("audit"): make_policy(relation=RelationId("governs")).replace(
                    files=changes, match=EndpointMatch.target
                ),
                PolicyName("links"): make_policy(relation=RelationId("links")),
                PolicyName("strict"): make_policy(relation=RelationId("governed_by")),
            },
        )

    def test_parse_fileset_expression__preserves_a_grouped_reference(self, compiled: Workspace) -> None:
        selection = compiled.parse_fileset_expression(FilesetExpression(' ("changes") '))

        assert selection.unwrap() == reference("changes")

    def test_parse_fileset_expression__identifies_an_unknown_reference(self, compiled: Workspace) -> None:
        selection = compiled.parse_fileset_expression(FilesetExpression("changes | absent"))

        assert selection.unwrap_err() == [UnknownFilesetArgument(fileset=FilesetName("absent"))]

    @pytest.mark.parametrize("text", ["changes | )", 'changes[unknown="x"]'])
    def test_parse_fileset_expression__rejects_invalid_syntax_and_properties(
        self, compiled: Workspace, text: str
    ) -> None:
        selection = compiled.parse_fileset_expression(FilesetExpression(text))

        assert selection.is_err(InvalidFilesetExpression)

    def test_get_relation__resolves_both_ids_to_the_canonical_relation(self, compiled: Workspace) -> None:
        for relation in compiled.relations:
            assert compiled.get_relation(relation.id) == relation
            assert compiled.get_relation(relation.reverse_id) == relation

    def test_task_contexts__resolves_only_requested_policies_in_the_canonical_direction(self) -> None:
        review, audit = PolicyName("review"), PolicyName("audit")
        relation = Relation(
            id=RelationId("tests"),
            reverse_id=RelationId("tested_by"),
            description=RelationDescription("Related tests."),
            reverse_description=RelationDescription("Tested modules."),
            rules=(),
        )
        compiled = Workspace(
            catalog=make_catalog(),
            jobs=JobCount(1),
            obsolete_pending_retention=timedelta(days=1),
            processor_prompt_template=DEFAULT_PROCESSOR_PROMPT_TEMPLATE,
            relations=(relation,),
            statuses=STATUS_DEFINITIONS,
            policies={
                review: make_policy(relation=relation.reverse_id).replace(
                    description=PolicyDescription("Check coverage.")
                ),
                audit: make_policy(relation=relation.id),
                PolicyName("other"): make_policy(relation=relation.id),
            },
        )

        contexts = compiled.task_contexts(iter([review, audit, review]))

        direction = RelationDirection(id=relation.id, description=relation.description)
        assert contexts == {
            review: TaskContext(description=PolicyDescription("Check coverage."), relation=direction),
            audit: TaskContext(description=None, relation=direction),
        }

    def test_task_contexts__empty_request(self, compiled: Workspace) -> None:
        assert compiled.task_contexts(()) == {}

    def test_directions_by_id__exposes_a_read_only_mapping_of_all_directions(self, compiled: Workspace) -> None:
        directions = compiled.directions_by_id

        assert set(directions) == {
            key for relation in compiled.relations for key in (relation.id, relation.reverse_id)
        }
        assert all(directions[key].id == key for key in directions)
        with pytest.raises(TypeError):
            directions[RelationId("governs")] = directions[RelationId("governed_by")]  # type: ignore[index]

    def test_replace__preserves_relation_lookups_after_use(self, compiled: Workspace) -> None:
        relation = compiled.get_relation(RelationId("governed_by"))
        directions = dict(compiled.directions_by_id)

        copied = compiled.replace()

        assert copied.get_relation(relation.reverse_id) == relation
        assert copied.directions_by_id == directions

    @pytest.mark.parametrize(
        ("names", "expected"),
        [
            ([], ["review", "coverage", "audit", "links", "strict"]),
            (["coverage"], ["coverage"]),
            (["strict", "review", "strict"], ["review", "strict"]),
        ],
    )
    def test_select_policies__returns_each_requested_policy_in_declaration_order(
        self, compiled: Workspace, names: list[str], expected: list[str]
    ) -> None:
        expected_policies = [(PolicyName(name), compiled.policies[PolicyName(name)]) for name in expected]

        selected = compiled.select_policies(policy_names=[PolicyName(name) for name in names]).unwrap()

        assert list(selected.items()) == expected_policies

    def test_select_policies__reports_distinct_unknown_names_in_request_order(self, compiled: Workspace) -> None:
        missing, wrong_name = PolicyName("missing"), PolicyName("Review")

        result = compiled.select_policies(policy_names=[missing, PolicyName("coverage"), wrong_name, missing])

        assert result.unwrap_err() == [
            policy_errors.UnknownPolicy(policy=missing),
            policy_errors.UnknownPolicy(policy=wrong_name),
        ]

    def test_select_policies__empty_configuration_rejects_explicit_names(self, compiled: Workspace) -> None:
        empty = compiled.replace(policies={})
        missing = PolicyName("review")

        assert empty.select_policies(policy_names=[missing]).unwrap_err() == [
            policy_errors.UnknownPolicy(policy=missing)
        ]
