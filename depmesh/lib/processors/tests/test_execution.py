import sys

import pydantic
import pytest

from depmesh.checks.entities import ProcessorName
from depmesh.lib.processors.execution import ExternalDecision, execute, unique_fields
from depmesh.lib.processors.tests.make import review_batch
from depmesh.processing.errors import ProcessorFailed, ProcessorStartFailed
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "workspace_scope"]

NAME = ProcessorName("assess")
BATCH = review_batch()


class TestExternalDecision:
    def test_model_validate__decodes_a_checked_id(self) -> None:
        decision = ExternalDecision.model_validate({"record_id": "CR-62-ba", "status": "passed", "report": None})

        assert decision.record_id == 62

    @pytest.mark.parametrize("record_id", [62, "62", "AR-62-ba", "CR-62-b", "CR-0-a", True, None])
    def test_model_validate__requires_a_positive_checked_id(self, record_id: object) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            ExternalDecision.model_validate({"record_id": record_id, "status": "passed", "report": None})

        (error,) = caught.value.errors()
        assert error["loc"] == ("record_id",)


@pytest.mark.usefixtures("workspace_scope")
class TestExecute:
    def test_returns_stdout_as_bytes_without_decoding_or_mixing_in_stderr(self) -> None:
        script = "import sys\nprint('log', file=sys.stderr)\nsys.stdout.buffer.write(sys.stdin.buffer.read())"

        output = execute(NAME, BATCH[0], (sys.executable, "-c", script), b"\xff\n", None)

        assert output.unwrap() == b"\xff\n"

    @pytest.mark.parametrize(("program", "cause"), [("./missing", FileNotFoundError), ("invalid\x00path", ValueError)])
    def test_reports_start_failure(self, program: str, cause: type[Exception]) -> None:
        (error,) = execute(NAME, BATCH[0], (program,), b"", None).unwrap_err()

        assert isinstance(error, ProcessorStartFailed)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert isinstance(error.cause, cause)
        assert error.reason

    def test_nonzero_exit_precedes_response_errors_and_reports_stderr(self) -> None:
        script = "import sys\nprint('invalid')\nprint('échec', file=sys.stderr, end='')\nraise SystemExit(7)"

        (error,) = execute(NAME, BATCH[0], (sys.executable, "-c", script), b"", None).unwrap_err()

        assert isinstance(error, ProcessorFailed)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert (error.returncode, error.stderr) == (7, "échec")


class TestUniqueFields:
    def test_preserves_fields_with_distinct_names(self) -> None:
        assert unique_fields([("Status", 1), ("status", 2)]) == {"Status": 1, "status": 2}

    def test_rejects_repeated_names_even_when_the_values_match(self) -> None:
        with pytest.raises(ValueError, match="duplicate"):
            unique_fields([("status", "passed"), ("status", "passed")])
