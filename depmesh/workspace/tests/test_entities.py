from __future__ import annotations

from datetime import timedelta

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.checks import errors as check_errors
from depmesh.checks.entities import (
    CheckDescription,
    CheckMode,
    CheckName,
    CheckRecordContext,
    ModeName,
    PairSelectionPolicy,
)
from depmesh.checks.tests.make import STATUS_FIELDS, make_check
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
from depmesh.filesets.tests.make import define, exact, make_catalog, reference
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
    @pytest.mark.parametrize("value", [None, 1, True, "1", "0s", "1ns", "P1D", "12:00:00"])
    def test_model_validate__rejects_invalid_retention_durations(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 3, "obsolete_pending_retention": value})

        (error,) = caught.value.errors()
        assert error["loc"] == ("obsolete_pending_retention",)

    def test_model_validate__constructs_typed_identifier_keys_and_references(self) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {"docs": {"files": "@/README.md", "properties": {"Doc_kind": "docs"}}},
                "relations": {"Doc_links": {"reverse_id": "linked_by"}},
                "checks": {"Doc_audit": {"relation": "linked_by", **STATUS_FIELDS}},
            }
        )

        (relation,) = config.relations
        (check,) = config.checks
        (fileset,) = config.filesets
        (prop,) = config.filesets[fileset].properties
        assert isinstance(fileset, FilesetName)
        assert isinstance(relation, RelationId)
        assert isinstance(config.relations[relation].reverse_id, RelationId)
        assert isinstance(check, CheckName)
        assert isinstance(config.checks[check].relation, RelationId)
        assert isinstance(prop, PropertyName)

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

    def test_model_validate__rejects_the_removed_file_selectors_table(self) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 3, "file_selectors": {"changed": ["tool"]}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("file_selectors",)
        assert error["type"] == "extra_forbidden"

    @pytest.mark.parametrize(
        "checks",
        [
            [{"relation": "governs", **STATUS_FIELDS}],
            {"2_audit": {"relation": "governs", **STATUS_FIELDS}},
            {"audit": "governs"},
        ],
    )
    def test_model_validate__requires_named_check_tables(self, checks: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({"version": 3, "checks": checks})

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
        source = CheckMode(files=changes, policy=PairSelectionPolicy.source)
        return Workspace(
            catalog=make_catalog(changes=define(exact("@/changes"))),
            obsolete_pending_retention=timedelta(days=1),
            relations=(
                make_relation("governs", "governed_by"),
                make_relation("tested_by", "tests"),
                make_relation("links", "linked_by"),
                make_relation("owns", "owned_by"),
            ),
            checks={
                CheckName("review"): make_check(relation=RelationId("governed_by")).replace(
                    modes={ModeName("feature"): source}
                ),
                CheckName("coverage"): make_check(relation=RelationId("tested_by")),
                CheckName("audit"): make_check(relation=RelationId("governs")).replace(
                    modes={
                        ModeName("default"): source,
                        ModeName("feature"): CheckMode(files=changes, policy=PairSelectionPolicy.target),
                    }
                ),
                CheckName("links"): make_check(relation=RelationId("links")),
                CheckName("strict"): make_check(relation=RelationId("governed_by")),
            },
        )

    def test_get_relation__resolves_both_ids_to_the_canonical_relation(self, compiled: Workspace) -> None:
        for relation in compiled.relations:
            assert compiled.get_relation(relation.id) == relation
            assert compiled.get_relation(relation.reverse_id) == relation

    def test_check_record_contexts__resolves_only_requested_checks_in_the_canonical_direction(self) -> None:
        review, audit = CheckName("review"), CheckName("audit")
        relation = Relation(
            id=RelationId("tests"),
            reverse_id=RelationId("tested_by"),
            description=RelationDescription("Related tests."),
            reverse_description=RelationDescription("Tested modules."),
            rules=(),
        )
        compiled = Workspace(
            catalog=make_catalog(),
            obsolete_pending_retention=timedelta(days=1),
            relations=(relation,),
            checks={
                review: make_check(relation=relation.reverse_id).replace(
                    description=CheckDescription("Check coverage.")
                ),
                audit: make_check(relation=relation.id),
                CheckName("other"): make_check(relation=relation.id),
            },
        )

        contexts = compiled.check_record_contexts(iter([review, audit, review]))

        direction = RelationDirection(id=relation.id, description=relation.description)
        assert contexts == {
            review: CheckRecordContext(description=CheckDescription("Check coverage."), relation=direction),
            audit: CheckRecordContext(description=None, relation=direction),
        }

    def test_check_record_contexts__empty_request(self, compiled: Workspace) -> None:
        assert compiled.check_record_contexts(()) == {}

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
        ("names", "relations", "expected"),
        [
            ([], [], ["review", "coverage", "audit", "links", "strict"]),
            (["strict", "review", "strict"], [], ["review", "strict"]),
            ([], ["governs"], ["review", "audit", "strict"]),
            ([], ["governed_by"], ["review", "audit", "strict"]),
            ([], ["tests", "governs", "governed_by", "tests"], ["review", "coverage", "audit", "strict"]),
            ([], ["owned_by"], []),
            (["strict", "links", "coverage", "review"], ["tests", "governs"], ["review", "coverage", "strict"]),
            (["coverage"], ["governs"], []),
        ],
    )
    def test_select_checks__intersects_names_and_relations_in_check_declaration_order(
        self, compiled: Workspace, names: list[str], relations: list[str], expected: list[str]
    ) -> None:
        expected_checks = [(CheckName(name), compiled.checks[CheckName(name)]) for name in expected]

        selected = compiled.select_checks(
            check_names=[CheckName(name) for name in names],
            relation_filters=[RelationId(value) for value in relations],
        ).unwrap()

        assert list(selected.items()) == expected_checks

    def test_select_checks__rejects_unknown_names_without_relation_filters(self, compiled: Workspace) -> None:
        missing = CheckName("missing")

        assert compiled.select_checks(check_names=[missing], relation_filters=()).unwrap_err() == [
            check_errors.UnknownCheck(check=missing)
        ]

    def test_select_checks__reports_distinct_unknown_names_then_relations_in_request_order(
        self, compiled: Workspace
    ) -> None:
        missing, wrong_name = CheckName("missing"), CheckName("Review")
        unknown, wrong_id = RelationId("unknown"), RelationId("Governs")

        result = compiled.select_checks(
            check_names=[missing, CheckName("coverage"), wrong_name, missing],
            relation_filters=[unknown, RelationId("tests"), wrong_id, unknown],
        )

        assert result.unwrap_err() == [
            check_errors.UnknownCheck(check=missing),
            check_errors.UnknownCheck(check=wrong_name),
            check_errors.UnknownRelationFilter(relation=unknown),
            check_errors.UnknownRelationFilter(relation=wrong_id),
        ]

    def test_select_checks__rejects_unknown_relation_ids_even_without_checks(self) -> None:
        compiled = Workspace(
            catalog=make_catalog(), relations=(), checks={}, obsolete_pending_retention=timedelta(days=1)
        )
        unknown = RelationId("unknown")

        assert compiled.select_checks(check_names=(), relation_filters=[unknown]).unwrap_err() == [
            check_errors.UnknownRelationFilter(relation=unknown)
        ]

    def test_select_check_modes__filters_defaults_in_declaration_order(self, compiled: Workspace) -> None:
        selected = compiled.select_check_modes(
            ModeName("default"),
            check_names=[CheckName("strict"), CheckName("coverage"), CheckName("audit")],
            relation_filters=[RelationId("governed_by")],
        ).unwrap()

        assert list(selected.items()) == [
            (CheckName("audit"), CheckMode(files=FilesetName("changes"), policy=PairSelectionPolicy.source)),
            (CheckName("strict"), CheckMode(files=None, policy=PairSelectionPolicy.either)),
        ]

    def test_select_check_modes__uses_the_mode_declared_by_each_check(self, compiled: Workspace) -> None:
        selected = compiled.select_check_modes(ModeName("feature"), check_names=(), relation_filters=()).unwrap()

        assert selected == {
            CheckName("review"): CheckMode(files=FilesetName("changes"), policy=PairSelectionPolicy.source),
            CheckName("audit"): CheckMode(files=FilesetName("changes"), policy=PairSelectionPolicy.target),
        }

    def test_select_check_modes__known_mode_can_have_no_matches_in_relation(self, compiled: Workspace) -> None:
        result = compiled.select_check_modes(
            ModeName("feature"), check_names=(), relation_filters=[RelationId("tests")]
        )

        assert result.unwrap() == {}

    @pytest.mark.parametrize(
        ("mode", "relation", "unsupported"), [("feature", "governs", "coverage"), ("default", "tests", "review")]
    )
    def test_select_check_modes__requires_mode_on_named_checks_excluded_by_relation(
        self, compiled: Workspace, mode: str, relation: str, unsupported: str
    ) -> None:
        requested = ModeName(mode)

        result = compiled.select_check_modes(
            requested,
            check_names=[CheckName("review"), CheckName("coverage")],
            relation_filters=[RelationId(relation)],
        )

        assert result.unwrap_err() == [check_errors.MissingCheckMode(check=CheckName(unsupported), mode=requested)]

    def test_select_check_modes__rejects_globally_unknown_mode_without_named_checks(self, compiled: Workspace) -> None:
        mode = ModeName("missing")

        result = compiled.select_check_modes(mode, check_names=(), relation_filters=[RelationId("tests")])

        assert result.unwrap_err() == [check_errors.UnknownMode(mode=mode)]

    def test_select_check_modes__rejects_unknown_relation_for_a_known_mode(self, compiled: Workspace) -> None:
        unknown = RelationId("unknown")

        result = compiled.select_check_modes(
            ModeName("feature"), check_names=(), relation_filters=[RelationId("governs"), unknown]
        )

        assert result.unwrap_err() == [check_errors.UnknownRelationFilter(relation=unknown)]

    def test_select_check_modes__reports_check_and_mode_errors_before_relation_errors(
        self, compiled: Workspace
    ) -> None:
        feature = ModeName("feature")
        coverage, missing = CheckName("coverage"), CheckName("missing")
        unknown = RelationId("unknown")

        result = compiled.select_check_modes(
            feature,
            check_names=[coverage, missing, CheckName("review"), coverage],
            relation_filters=[RelationId("governs"), unknown, unknown],
        )

        assert result.unwrap_err() == [
            check_errors.MissingCheckMode(check=coverage, mode=feature),
            check_errors.UnknownCheck(check=missing),
            check_errors.UnknownRelationFilter(relation=unknown),
        ]
