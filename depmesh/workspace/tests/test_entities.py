from __future__ import annotations

import pydantic
import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.filesets import ExactPathSelection, PropertySelection
from depmesh.filesets.entities import (
    MISSING,
    BindingName,
    FilesetName,
    LiteralConstraint,
    PropertyConstraint,
    PropertyName,
    PropertyValue,
    VariableConstraint,
)
from depmesh.workspace import Config


class TestConfig:
    def test_model_validate__requires_explicit_version(self) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({})

    @pytest.mark.parametrize("version", [True, 1, 2.0, "2", 3])
    def test_model_validate__rejects_other_versions(self, version: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            Config.model_validate({"version": version})

    def test_model_validate__preserves_fileset_name_and_path_whitespace(self) -> None:
        config = Config.model_validate({"version": 2, "filesets": {"a": "@/a.md", " a ": "@//a.md "}})

        assert config.filesets[FilesetName("a")].selection == ExactPathSelection(path=ProjectPathId("@/a.md"))
        assert config.filesets[FilesetName(" a ")].selection == ExactPathSelection(path=ProjectPathId("@/a.md "))

    @pytest.mark.parametrize(
        "filesets",
        [
            {"a": "unknown"},
            {"a": "b", "b": "a"},
            {"a": "@/../outside"},
            {"a": {"glob": "@/src/{*bad-name}.py"}},
            {"a": {"glob": "@/../*.py"}},
            {"a": {"intersection": []}},
            {"a": {"difference": ["@/a.md"]}},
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
    def test_model_validate__rejects_invalid_relation_pairs(self, relations: object) -> None:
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
        ("value", "expected"),
        [
            ("$M?", VariableConstraint(name=BindingName("M"), optional=True)),
            ("  $M?  ", LiteralConstraint(values=frozenset({PropertyValue("  $M?  ")}))),
            (["", "  "], LiteralConstraint(values=frozenset({MISSING, PropertyValue("  ")}))),
        ],
    )
    def test_model_validate__classifies_property_constraint(
        self, value: str | list[str], expected: PropertyConstraint
    ) -> None:
        selector = {"fileset": "a", "properties": {"module": value}}
        config = Config.model_validate(
            {
                "version": 2,
                "relations": [{"id": "tested_by", "reverse_id": "tests"}],
                "filesets": {"a": {"files": "@/a.md", "properties": {"module": "a"}}},
                "rules": [{"relation": "tested_by", "source": selector, "target": selector}],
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
            {"relation": "tests", "source": "a", "target": "a"},
            {"relation": "unknown", "source": "a", "target": "a"},
            {"relation": "tested_by", "input": {"type": "glob", "pattern": "@/a.py"}, "target": "a"},
            {"relation": "tested_by", "source": "a", "target": "a", "output": {"type": "list"}},
            {"relation": "tested_by", "source": {"union": ["a", {"glob": "@/a.md"}]}, "target": "a"},
            {"relation": "tested_by", "source": {"properties": {"module": "@/a.md"}}, "target": "a"},
            {"relation": "tested_by", "source": {"properties": {"module": []}}, "target": "a"},
            {"relation": "tested_by", "source": {"properties": {"module": ["$M"]}}, "target": "a"},
            {"relation": "tested_by", "source": {"properties": {"module": "$M"}}, "target": "a"},
            {"relation": "tested_by", "source": {"properties": {"module": "$invalid-name"}}, "target": "a"},
            {
                "relation": "tested_by",
                "source": {"fileset": "a", "properties": {"module": "$ M?"}},
                "target": {"fileset": "a", "properties": {"module": "$M"}},
            },
            {"relation": "tested_by", "source": {"properties": {"identity": "literal"}}, "target": "a"},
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
