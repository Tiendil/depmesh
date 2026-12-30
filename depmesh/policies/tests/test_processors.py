import sys
from pathlib import Path

import pydantic
import pytest

from depmesh.policies.entities import ActionRequestConfig, PolicyDefinition, ProcessorKind, ProcessorName
from depmesh.policies.processors import parse_processor, processor_module_name
from depmesh.policies.tests.fixtures import custom_processor
from depmesh.policies.tests.make import STATUS_FIELDS

__all__ = ["custom_processor"]

POLICY = {"relation": "governs", **STATUS_FIELDS}
CONSTANT = {"kind": "constant", "input": ["pending"], "output": ["passed"]}


class TestProcessorModuleName:
    @pytest.mark.parametrize(
        ("kind", "expected"),
        [
            ("constant", "depmesh.lib.processors.constant"),
            ("depmesh.lib.processors.codex_cli", "depmesh.lib.processors.codex_cli"),
            ("team.reviews.constant", "team.reviews.constant"),
        ],
    )
    def test_only_qualifies_short_names(self, kind: str, expected: str) -> None:
        assert processor_module_name(ProcessorKind(kind)) == expected


class TestParseProcessor:
    def test_loads_an_action_request_and_keeps_its_ordered_outputs(self) -> None:
        processor = parse_processor(
            {
                "kind": "action_request",
                "input": ["pending"],
                "output": ["passed", "failed"],
                "text": "Check {source}.",
            }
        )

        assert isinstance(processor, ActionRequestConfig)
        assert processor.input == ("pending",)
        assert processor.output == ("passed", "failed")
        assert processor.text == "Check {source}."
        assert parse_processor(processor) == processor

    @pytest.mark.parametrize(("field", "value"), [("text", "{unknown}"), ("batch_by", "pair")])
    def test_locates_invalid_action_request_fields(self, field: str, value: str) -> None:
        definition = {**CONSTANT, "kind": "action_request", "text": "Review.", field: value}

        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "processors": {"review": definition}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("processors", "review", field)

    @pytest.mark.parametrize("kind", ["constant", "depmesh.lib.processors.constant"])
    def test_keeps_the_declared_kind_when_loading_built_ins(self, kind: str) -> None:
        processor = parse_processor({**CONSTANT, "kind": kind})

        assert processor.kind == kind
        assert processor.output == ("passed",)

    @pytest.mark.parametrize("kind", ["codex", "depmesh.lib.processors.codex"])
    def test_rejects_the_removed_codex_kind(self, kind: str) -> None:
        definition = {**CONSTANT, "kind": kind, "prompt": "Review."}

        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "processors": {"finish": definition}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("processors", "finish")
        assert kind in error["msg"]

    def test_validates_custom_settings_without_running_the_processor(self, custom_processor: Path) -> None:
        custom_processor.write_text(
            custom_processor.read_text() + "\ndef run(name, processor, batch): raise AssertionError\n"
        )
        definition = {**CONSTANT, "kind": "depmesh_test_processors.review", "reason": "Evidence"}
        policy = PolicyDefinition.model_validate({**POLICY, "processors": {"finish": definition}})

        processor = policy.processors[ProcessorName("finish")]
        assert processor.kind == "depmesh_test_processors.review"
        assert processor.model_dump()["reason"] == "Evidence"

    @pytest.mark.parametrize(
        ("settings", "field"),
        [({}, "reason"), ({"reason": 3}, "reason"), ({"reason": "OK", "unexpected": True}, "unexpected")],
    )
    def test_locates_invalid_custom_fields(
        self, custom_processor: Path, settings: dict[str, object], field: str
    ) -> None:
        definition = {**CONSTANT, "kind": "depmesh_test_processors.review", **settings}

        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "processors": {"finish": definition}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("processors", "finish", field)

    @pytest.mark.parametrize(("field", "replacement"), [("kind", "constant"), ("output", ("failed",))])
    def test_rejects_changes_to_shared_settings(self, custom_processor: Path, field: str, replacement: object) -> None:
        custom_processor.write_text(f"""from pydantic import field_validator
from depmesh.policies.entities import ProcessorConfig

class Config(ProcessorConfig):
    @field_validator({field!r})
    @classmethod
    def change(cls, value):
        return {replacement!r}

def run(name, processor, batch): pass
""")
        definition = {**CONSTANT, "kind": "depmesh_test_processors.review"}

        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "processors": {"finish": definition}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("processors", "finish")
        assert field in error["msg"]

    def test_rejects_unknown_settings_even_when_the_custom_model_ignores_them(self, custom_processor: Path) -> None:
        custom_processor.write_text("""from depmesh.policies.entities import ProcessorConfig
class Config(ProcessorConfig, extra="ignore"): pass
def run(name, processor, batch): pass
""")
        definition = {**CONSTANT, "kind": "depmesh_test_processors.review", "unexpected": True}

        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "processors": {"finish": definition}})

        (error,) = caught.value.errors()
        assert error["loc"] == ("processors", "finish", "unexpected")

    def test_never_tries_a_top_level_import_for_a_short_name(self, custom_processor: Path) -> None:
        package = custom_processor.parent
        (package / "__init__.py").write_text(custom_processor.read_text())
        definition = {**CONSTANT, "kind": package.name, "reason": "Evidence"}

        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "processors": {"finish": definition}})

        (error,) = caught.value.errors()
        assert error["loc"][:2] == ("processors", "finish")
        assert package.name in error["msg"]
        assert package.name not in sys.modules

    @pytest.mark.parametrize(
        "kind", ["", " ", 42, b"command", ".constant", "invalid.", "pkg..constant", "missing.constant"]
    )
    def test_rejects_invalid_or_unavailable_kinds_without_fallback(self, kind: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "processors": {"finish": {**CONSTANT, "kind": kind}}})

        (error,) = caught.value.errors()
        assert error["loc"][:2] == ("processors", "finish")

    @pytest.mark.parametrize(
        ("source", "detail"),
        [
            ("from .missing_dependency import policy", "missing_dependency"),
            ("raise RuntimeError('import failed')", "import failed"),
            ("def run(name, processor, batch): pass", "Config"),
            ("Config = object\ndef run(name, processor, batch): pass", "Config"),
            ("class Config(ProcessorConfig): pass", "run"),
            ("class Config(ProcessorConfig): pass\nrun = 'wrong'", "run"),
            ("class Config(ProcessorConfig): pass\ndef run(batch): pass", "run"),
            ("class Config(ProcessorConfig): pass\nasync def run(name, processor, batch): pass", "run"),
            ("class Config(ProcessorConfig): pass\ndef run(name, processor, batch): yield batch", "run"),
            (
                "class Config(ProcessorConfig): pass\nclass Runner:\n"
                "    async def __call__(self, name, processor, batch): pass\nrun = Runner()",
                "run",
            ),
        ],
    )
    def test_reports_broken_imports_and_invalid_module_contracts(
        self, custom_processor: Path, source: str, detail: str
    ) -> None:
        custom_processor.write_text("from depmesh.policies.entities import ProcessorConfig\n" + source)
        definition = {**CONSTANT, "kind": "depmesh_test_processors.review"}

        with pytest.raises(pydantic.ValidationError) as caught:
            PolicyDefinition.model_validate({**POLICY, "processors": {"finish": definition}})

        (error,) = caught.value.errors()
        assert error["loc"][:2] == ("processors", "finish")
        assert "depmesh_test_processors.review" in error["msg"]
        assert detail in error["msg"]
