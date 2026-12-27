import pydantic
import pytest

from depmesh.processing.entities import ProcessingLimits, ProcessorDecision


class TestProcessingLimits:
    @pytest.mark.parametrize("name", ["at_most", "max_dispatches", "jobs"])
    @pytest.mark.parametrize("value", [0, -1])
    def test_model_validate__requires_positive_counts(self, name: str, value: int) -> None:
        limits = {
            "at_most": None,
            "max_dispatches": None,
            "launch_window": None,
            "frontier": False,
            "jobs": 1,
            name: value,
        }

        with pytest.raises(pydantic.ValidationError) as caught:
            ProcessingLimits.model_validate(limits)

        (error,) = caught.value.errors()
        assert error["loc"] == (name,)

    @pytest.mark.parametrize("extra", [{}, {"jobs": None}, {"jobs": True}, {"jobs": 1.0}, {"jobs": "1"}])
    def test_model_validate__requires_an_explicit_integer_job_count(self, extra: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ProcessingLimits.model_validate(
                {"at_most": None, "max_dispatches": None, "launch_window": None, "frontier": False, **extra}
            )

        (error,) = caught.value.errors()
        assert error["loc"] == ("jobs",)

    @pytest.mark.parametrize("extra", [{}, {"launch_window": "0s"}, {"launch_window": "-1s"}, {"launch_window": 1}])
    def test_model_validate__requires_a_positive_duration_or_explicit_none(self, extra: dict[str, object]) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ProcessingLimits.model_validate(
                {"at_most": None, "max_dispatches": None, "frontier": False, "jobs": 1, **extra}
            )

        (error,) = caught.value.errors()
        assert error["loc"] == ("launch_window",)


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

    @pytest.mark.parametrize("record_id", [0, -1, True, 1.0, "1", None])
    def test_model_validate__requires_a_positive_integer_id(self, record_id: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ProcessorDecision.model_validate({"record_id": record_id, "status": "passed", "report": None})

        (error,) = caught.value.errors()
        assert error["loc"] == ("record_id",)
