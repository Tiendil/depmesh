import pydantic
import pytest

from depmesh.checks.entities import BatchPolicy, ProcessorName
from depmesh.lib.processors.constant import Config, run
from depmesh.lib.processors.tests.make import review_batch

CONSTANT = {"kind": "constant", "input": ["pending"], "output": ["passed"]}


class TestConfig:
    def test_model_validate__accepts_one_output_and_shared_batch_settings(self) -> None:
        definition = {**CONSTANT, "batch_by": "target", "max_batch_size": 2}
        processor = Config.model_validate(definition)

        assert processor.kind == "constant"
        assert processor.output == ("passed",)
        assert processor.batch_by == BatchPolicy.target
        assert processor.max_batch_size == 2

    @pytest.mark.parametrize("output", [[], ["passed", "failed"]])
    def test_model_validate__requires_exactly_one_output(self, output: list[str]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({**CONSTANT, "output": output})

        (error,) = caught.value.errors()
        assert error["loc"] == ("output",)

    @pytest.mark.parametrize(
        "extra",
        [
            {"command": ["tool"]},
            {"prompt": "Review."},
            {"timeout": "1s"},
            {"model": "small"},
            {"reasoning_effort": "high"},
        ],
    )
    def test_model_validate__rejects_other_processor_fields(self, extra: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            Config.model_validate({**CONSTANT, **extra})

        (error,) = caught.value.errors()
        assert error["loc"] == tuple(extra)


class TestRun:
    @pytest.mark.parametrize("status", ["passed", "pending"])
    def test_returns_the_declared_status_without_supplying_a_report(self, status: str) -> None:
        processor = Config.model_validate(
            {"kind": "constant", "input": ["review"], "output": [status], "batch_by": "frontier"}
        )

        decisions = run(ProcessorName("assign"), processor, review_batch()).unwrap()

        assert [(decision.record_id, decision.status, decision.report) for decision in decisions] == [
            (7, status, None),
            (3, status, None),
        ]
