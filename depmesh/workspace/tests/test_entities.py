from __future__ import annotations

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.discovery.entities import Relation, Rule, RuleExpressionText
from depmesh.domain.entities import RelationDescription, RelationId
from depmesh.filesets import ExactPathSelection, PropertySelection
from depmesh.filesets.entities import (
    MISSING,
    BindingName,
    FilesetName,
    LiteralConstraint,
    PropertyConstraint,
    PropertyName,
    PropertyValue,
    SelectionLocation,
    SelectionOwner,
    VariableConstraint,
    fileset_owner,
)
from depmesh.filesets.tests.make import reference
from depmesh.workspace.entities import Config, RelationInput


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
            id=RelationId("links"), reverse_id=RelationId("linked_by")
        )


class TestConfig:
    def test_model_validate__requires_explicit_version(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({})

    @pytest.mark.parametrize("version", [True, 1, 2.0, "2", 3])
    def test_model_validate__rejects_other_versions(self, version: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({"version": version})

    def test_model_validate__preserves_fileset_name_and_path_whitespace(self) -> None:
        config = Config.model_validate({"version": 2, "filesets": {"a": "@/a.md", " a ": '"@//a.md "'}})

        assert config.filesets[FilesetName("a")].selection == ExactPathSelection(path=ProjectPathId("@/a.md"))
        assert config.filesets[FilesetName(" a ")].selection == ExactPathSelection(path=ProjectPathId("@/a.md "))

    @pytest.mark.parametrize(
        "filesets",
        [
            {"a": "unknown"},
            {"a": "b", "b": "a"},
            {"a": "@/../outside"},
            {"a": "@/src/{*bad-name}.py"},
            {"a": "@/../*.py"},
            {"a": {"glob": "@/src/*.py"}},
            {"a": {"union": ["@/a.md", "@/b.md"]}},
            {"a": {"intersection": ["@/a.md", "@/b.md"]}},
            {"a": {"difference": ["@/a.md", "@/b.md"]}},
            {"a": {"files": {"glob": "@/src/*.py"}}},
            {"a": {"files": "@/a.md", "properties": {"module": "a"}}, "b": 'a | *[module="a"]'},
            {"a": ["@/a.md"]},
            {"a": {"files": "@/a.md", "unknown": True}},
            {"a": {"files": "@/a.md", "properties": {"identity": "reserved"}}},
            {"a": {"files": "@/a.md", "properties": {" label ": "literal"}}},
            {"a": {"files": "@/a.md", "properties": {"label": "{unknown}"}}},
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
            Config.model_validate({"version": 2, "filesets": filesets})

    def test_model_validate__locates_each_invalid_selection_once(self) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate(
                {
                    "version": 2,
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
            Config.model_validate({"version": 2, "relations": {"links": {"reverse_id": "linked_by", "rules": [text]}}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("relations", "links", "rules")
        assert f"rule `{text}` > target selection" in error["msg"]

    @pytest.mark.parametrize(
        "relations",
        [
            [{"id": "test_for", "reverse_id": "tests"}],
            {"test_for": {}},
            {"": {"reverse_id": "tests"}},
            {"TEST_FOR": {"reverse_id": "tests"}},
            {" test_for ": {"reverse_id": "tests"}},
            {"test-for": {"reverse_id": "tests"}},
            {"test_for": {"reverse_id": "TESTS"}},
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
            Config.model_validate({"version": 2, "relations": relations})

    def test_model_validate__names_the_relation_with_matching_direction_ids(self) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate(
                {
                    "version": 2,
                    "relations": {
                        "links": {"reverse_id": "linked_by"},
                        "test_for": {"reverse_id": "test_for"},
                    },
                }
            )

        (error,) = caught.value.errors()
        assert "`test_for`" in error["msg"]
        assert "canonical and reverse relation ids must differ" in error["msg"]

    def test_model_validate__rejects_duplicate_direction_ids(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="duplicate relation id `tests`"):
            Config.model_validate(
                {
                    "version": 2,
                    "relations": {
                        "test_for": {"reverse_id": "tests"},
                        "tests": {"reverse_id": "test"},
                    },
                }
            )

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
                "version": 2,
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
            "a => unknown",
            "a | @/src/*.md => a",
            'a => a - glob("@/a.md")',
            'exact("@/a.md") => a',
            '*[module="@/a.md"] => a',
            'a => *[module in ["a", "@/a.md"]]',
            "*[module in []] => a",
            "*[module in [$M]] => a[module=$M]",
            "*[module=$M] => a",
            "a => *[module=$M]",
            "*[module=$invalid-name] => a",
            "a[module=$ M?] => a[module=$M]",
            '*[identity="literal"] => a',
            '*[unknown="x"] => a',
        ],
    )
    def test_model_validate__rejects_invalid_rules(self, rule: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate(
                {
                    "version": 2,
                    "relations": {"tested_by": {"reverse_id": "tests", "rules": [rule]}},
                    "filesets": {"a": {"files": "@/a.md", "properties": {"module": "a"}}},
                }
            )

    @pytest.mark.parametrize("rules", [[], ["[] => []"], [{"relation": "links", "expression": "[] => []"}]])
    def test_model_validate__rejects_top_level_rules(self, rules: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({"version": 2, "relations": {"links": {"reverse_id": "linked_by"}}, "rules": rules})

        (error,) = caught.value.errors()
        assert error["loc"] == ("rules",)
        assert error["type"] == "extra_forbidden"

    def test_model_validate__rejects_unknown_top_level_fields(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({"version": 2, "unknown": True})

    def test_declared_relations__keeps_unused_relations_in_declaration_order(self) -> None:
        config = Config.model_validate(
            {
                "version": 2,
                "relations": {
                    "tests": {"reverse_id": "tested_by"},
                    "docs": {"reverse_id": "docs_for", "rules": []},
                },
            }
        )

        assert config.declared_relations == (
            Relation(id=RelationId("tests"), reverse_id=RelationId("tested_by")),
            Relation(id=RelationId("docs"), reverse_id=RelationId("docs_for")),
        )

    def test_declared_relations__groups_rules_in_declaration_order(self) -> None:
        config = Config.model_validate(
            {
                "version": 2,
                "filesets": {"a": "@/a", "b": "@/b", "c": "@/c"},
                "relations": {
                    "tests": {"reverse_id": "tested_by", "rules": ["b => a", "a => b"]},
                    "unused": {"reverse_id": "unused_by"},
                    "docs": {"reverse_id": "docs_for", "rules": ["a => c"]},
                },
            }
        )

        assert config.declared_relations == (
            Relation(
                id=RelationId("tests"),
                reverse_id=RelationId("tested_by"),
                rules=(
                    Rule(expression=RuleExpressionText("b => a"), source=reference("b"), target=reference("a")),
                    Rule(expression=RuleExpressionText("a => b"), source=reference("a"), target=reference("b")),
                ),
            ),
            Relation(id=RelationId("unused"), reverse_id=RelationId("unused_by")),
            Relation(
                id=RelationId("docs"),
                reverse_id=RelationId("docs_for"),
                rules=(Rule(expression=RuleExpressionText("a => c"), source=reference("a"), target=reference("c")),),
            ),
        )

    def test__selection_roots__locates_definitions_and_both_endpoints_in_declaration_order(self) -> None:
        config = Config.model_validate(
            {
                "version": 2,
                "relations": {
                    "links": {"reverse_id": "linked_by", "rules": ["both => a", "z => both"]},
                    "docs": {"reverse_id": "docs_for", "rules": ["a => z"]},
                },
                "filesets": {"z": "@/z", "a": "@/a", "both": "z | a"},
            }
        )

        assert list(config._selection_roots()) == [
            (config.filesets[FilesetName("z")].selection, SelectionLocation(fileset_owner(FilesetName("z")))),
            (config.filesets[FilesetName("a")].selection, SelectionLocation(fileset_owner(FilesetName("a")))),
            (config.filesets[FilesetName("both")].selection, SelectionLocation(fileset_owner(FilesetName("both")))),
            (reference("both"), SelectionLocation(SelectionOwner("rule `both => a` (`links`) > source"))),
            (reference("a"), SelectionLocation(SelectionOwner("rule `both => a` (`links`) > target"))),
            (reference("z"), SelectionLocation(SelectionOwner("rule `z => both` (`links`) > source"))),
            (reference("both"), SelectionLocation(SelectionOwner("rule `z => both` (`links`) > target"))),
            (reference("a"), SelectionLocation(SelectionOwner("rule `a => z` (`docs`) > source"))),
            (reference("z"), SelectionLocation(SelectionOwner("rule `a => z` (`docs`) > target"))),
        ]
