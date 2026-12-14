from __future__ import annotations

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.domain.entities import RelationId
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
    VariableConstraint,
    fileset_owner,
)
from depmesh.workspace import Config
from depmesh.workspace.entities import RuleEndpoint, rule_endpoint_owner


class TestRuleEndpointOwner:
    @pytest.mark.parametrize(
        ("side", "expected"),
        [
            (RuleEndpoint.source, "rule 2 (`tested_by`) > source"),
            (RuleEndpoint.target, "rule 2 (`tested_by`) > target"),
        ],
    )
    def test_labels_rule_number_relation_and_side(self, side: RuleEndpoint, expected: str) -> None:
        assert rule_endpoint_owner(2, RelationId("tested_by"), side) == expected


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
                    "relations": [{"id": "links", "reverse_id": "linked_by"}],
                    "rules": [
                        {"relation": "links", "expression": "a & ) => b"},
                        {"relation": "links", "expression": "a => a - )"},
                        {"relation": "links", "expression": "\n  a =>\n  b & )"},
                    ],
                }
            )

        errors = caught.value.errors()
        assert [error["loc"] for error in errors] == [
            ("filesets", "docs", "files"),
            ("rules", 0, "expression"),
            ("rules", 1, "expression"),
            ("rules", 2, "expression"),
        ]
        assert "line 1, column 5" in errors[0]["msg"]
        assert "source" in errors[1]["msg"] and "line 1, column 5" in errors[1]["msg"]
        assert "target" in errors[2]["msg"] and "line 1, column 10" in errors[2]["msg"]
        assert "target" in errors[3]["msg"] and "line 3, column 7" in errors[3]["msg"]

    @pytest.mark.parametrize(
        "relations",
        [
            [{"id": "test_for"}],
            [{"id": "test_for", "reverse_id": "test_for"}],
            [{"id": "test_for", "reverse_id": "TESTS"}],
            [{"id": "test_for", "reverse_id": " "}],
            [{"id": "test_for", "reverse_id": "tests", "description": ""}],
        ],
    )
    def test_model_validate__rejects_invalid_relations(self, relations: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({"version": 2, "relations": relations})

    def test_model_validate__rejects_duplicate_direction_ids(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="duplicate relation id `tests`"):
            Config.model_validate(
                {
                    "version": 2,
                    "relations": [
                        {"id": "test_for", "reverse_id": "tests"},
                        {"id": "tests", "reverse_id": "test"},
                    ],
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
                "relations": [{"id": "tested_by", "reverse_id": "tests"}],
                "filesets": {"a": {"files": "@/a.md", "properties": {"module": "a"}}},
                "rules": [{"relation": "tested_by", "expression": f"{selector} => {selector}"}],
            }
        )

        (rule,) = config.rules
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
            {"relation": "tests", "expression": "a => a"},
            {"relation": "unknown", "expression": "a => a"},
            {"relation": "tested_by"},
            {"relation": "tested_by", "source": "a", "target": "a"},
            {"relation": "tested_by", "expression": "a => a", "source": "a"},
            {"relation": "tested_by", "expression": "a => a", "target": "a"},
            {"relation": "tested_by", "expression": "a => a", "output": {"type": "list"}},
            {"relation": "tested_by", "expression": {"source": "a", "target": "a"}},
            {"relation": "tested_by", "expression": ["a", "a"]},
            {"relation": "tested_by", "expression": b"a => a"},
            {"relation": "tested_by", "expression": "a -> a"},
            {"relation": "tested_by", "expression": "a | @/src/*.md => a"},
            {"relation": "tested_by", "expression": 'a => a - glob("@/a.md")'},
            {"relation": "tested_by", "expression": 'exact("@/a.md") => a'},
            {"relation": "tested_by", "expression": '*[module="@/a.md"] => a'},
            {"relation": "tested_by", "expression": 'a => *[module in ["a", "@/a.md"]]'},
            {"relation": "tested_by", "expression": "*[module in []] => a"},
            {"relation": "tested_by", "expression": "*[module in [$M]] => a[module=$M]"},
            {"relation": "tested_by", "expression": "*[module=$M] => a"},
            {"relation": "tested_by", "expression": "a => *[module=$M]"},
            {"relation": "tested_by", "expression": "*[module=$invalid-name] => a"},
            {"relation": "tested_by", "expression": "a[module=$ M?] => a[module=$M]"},
            {"relation": "tested_by", "expression": '*[identity="literal"] => a'},
            {"relation": "tested_by", "expression": '*[unknown="x"] => a'},
        ],
    )
    def test_model_validate__rejects_invalid_rules(self, rule: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate(
                {
                    "version": 2,
                    "relations": [{"id": "tested_by", "reverse_id": "tests"}],
                    "filesets": {"a": {"files": "@/a.md", "properties": {"module": "a"}}},
                    "rules": [rule],
                }
            )

    def test_model_validate__rejects_unknown_top_level_fields(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({"version": 2, "unknown": True})

    def test__selection_roots__locates_definitions_and_both_endpoints_in_declaration_order(self) -> None:
        config = Config.model_validate(
            {
                "version": 2,
                "relations": [{"id": "links", "reverse_id": "linked_by"}],
                "filesets": {"z": "@/z", "a": "@/a", "both": "z | a"},
                "rules": [
                    {"relation": "links", "expression": "both => a"},
                    {"relation": "links", "expression": "z => both"},
                ],
            }
        )

        relation = RelationId("links")
        assert list(config._selection_roots()) == [
            (config.filesets[FilesetName("z")].selection, SelectionLocation(fileset_owner(FilesetName("z")))),
            (config.filesets[FilesetName("a")].selection, SelectionLocation(fileset_owner(FilesetName("a")))),
            (config.filesets[FilesetName("both")].selection, SelectionLocation(fileset_owner(FilesetName("both")))),
            (config.rules[0].source, SelectionLocation(rule_endpoint_owner(1, relation, RuleEndpoint.source))),
            (config.rules[0].target, SelectionLocation(rule_endpoint_owner(1, relation, RuleEndpoint.target))),
            (config.rules[1].source, SelectionLocation(rule_endpoint_owner(2, relation, RuleEndpoint.source))),
            (config.rules[1].target, SelectionLocation(rule_endpoint_owner(2, relation, RuleEndpoint.target))),
        ]
