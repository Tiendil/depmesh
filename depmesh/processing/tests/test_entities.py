import pydantic
import pytest

from depmesh.processing.entities import ProcessorDecision


class TestProcessorDecision:
    @pytest.mark.parametrize("status", ["pending", " Passed "])
    def test_validate_pending__accepts_a_null_report_and_preserves_exact_status(self, status: str) -> None:
        decision = ProcessorDecision.model_validate({"record_id": 1, "status": status, "report": None})

        assert (decision.record_id, decision.status, decision.report) == (1, status, None)

    @pytest.mark.parametrize("report", ["", " Résumé\r\nnext line\n"])
    def test_validate_report_text__preserves_report_text(self, report: str) -> None:
        decision = ProcessorDecision.model_validate({"record_id": 1, "status": "failed", "report": report})

        assert decision.report == report

    @pytest.mark.parametrize(
        "data",
        [
            {"status": "passed", "report": None},
            {"record_id": 1, "report": None},
            {"record_id": 1, "status": "", "report": None},
            {"record_id": 1, "status": 1, "report": None},
            {"record_id": 1, "status": "passed"},
            {"record_id": 1, "status": "passed", "report": "\ud800"},
            {"record_id": 1, "status": "passed", "report": 42},
            {"record_id": 1, "status": "pending", "report": ""},
            {"record_id": 1, "status": "pending", "report": "details"},
            {"record_id": 1, "status": "passed", "report": None, "extra": False},
        ],
    )
    def test_model_validate__rejects_invalid_decisions(self, data: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError):
            ProcessorDecision.model_validate(data)

    @pytest.mark.parametrize("record_id", [0, -1, True, 1.0, "1", "CR-1-b", None])
    def test_model_validate__requires_a_positive_integer_id(self, record_id: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ProcessorDecision.model_validate({"record_id": record_id, "status": "passed", "report": None})

        (error,) = caught.value.errors()
        assert error["loc"] == ("record_id",)
