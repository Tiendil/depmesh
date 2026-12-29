from collections.abc import Callable
from pathlib import Path

import pytest
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.paths import PathInput

from depmesh.check_records import processing_frontier, resolve_record_selection
from depmesh.check_records.tests.helpers import ALL_CHECKS, queue
from depmesh.checks.entities import CheckedRecordId, CheckReport, CheckStatus, ProcessorConfig, ProcessorName, RecordId
from depmesh.checks.tests.fixtures import custom_processor
from depmesh.lib.processors.command import CommandDecision
from depmesh.lib.processors.tests.make import review_batch
from depmesh.processing.entities import ProcessorDecision
from depmesh.processing.errors import InvalidProcessorResponse, ProcessorExecutionFailed, ProcessorStartFailed
from depmesh.processing.processors import collect_decisions, dispatch
from depmesh.processing.tests.helpers import processors
from depmesh.storage.tests.helpers import read_records, storage_scope
from depmesh.workspace import workspace
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["custom_processor", "project", "runtime_settings", "storage_scope", "workspace_scope"]

NAME = ProcessorName("assess")
BATCH = review_batch()
PROCESSOR = ProcessorConfig.model_validate({"kind": "command", "input": ["review"], "output": ["passed"]})
CUSTOM = {
    "kind": "depmesh_test_processors.review",
    "reason": "Evidence",
    "input": ["pending", "review"],
    "output": ["passed", "pending"],
    "batch_by": "frontier",
}


class TestCollectDecisions:
    @pytest.mark.parametrize("ids", [(), (7,)], ids=["empty", "partial"])
    def test_identifies_missing_record_ids(self, ids: tuple[int, ...]) -> None:
        decisions = [
            ProcessorDecision(record_id=RecordId(value), status=CheckStatus("passed"), report=None) for value in ids
        ]

        (error,) = collect_decisions(NAME, PROCESSOR, BATCH, decisions).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert "missing" in error.reason
        assert "CR-3-d" in error.reason
        assert ("CR-7-h" in error.reason) == (7 not in ids)
        assert "line" not in error.reason

    @pytest.mark.parametrize(
        ("record_id", "status", "reason"),
        [
            (7, "passed", ("duplicate", "CR-7-h")),
            (9, "passed", ("unexpected", "CR-9-j")),
            (3, "failed", ("output",)),
            (3, "passed ", ("output",)),
        ],
    )
    @pytest.mark.parametrize(("decision", "unit"), [(CommandDecision, "line"), (ProcessorDecision, "decision")])
    def test_invalid_decision_identifies_its_position_and_the_batch(
        self,
        record_id: int,
        status: str,
        reason: tuple[str, ...],
        decision: type[ProcessorDecision],
        unit: str,
    ) -> None:
        encode: Callable[[int], str | int] = CheckedRecordId.build if decision is CommandDecision else int
        decisions = [
            decision.model_validate({"record_id": encode(7), "status": "passed", "report": "OK."}),
            decision.model_validate({"record_id": encode(record_id), "status": status, "report": "Details."}),
        ]

        (error,) = collect_decisions(NAME, PROCESSOR, BATCH, decisions).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert f"{unit} 2" in error.reason
        assert all(fragment in error.reason for fragment in reason)

    def test_indexes_decisions_by_id_independently_of_order(self) -> None:
        decisions = [
            ProcessorDecision(record_id=RecordId(3), status=CheckStatus("passed"), report=CheckReport("Details.")),
            ProcessorDecision(record_id=RecordId(7), status=CheckStatus("passed"), report=None),
        ]

        assert collect_decisions(NAME, PROCESSOR, BATCH, decisions).unwrap() == {
            7: ("passed", None),
            3: ("passed", "Details."),
        }


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestDispatch:
    def test_constant_returns_decisions_for_only_the_supplied_records_without_writing(self) -> None:
        first, other, last = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/c", "@/d"),
            ("documentation", "@/e", "@/f"),
        )
        with processors(
            finish={"kind": "constant", "input": ["pending"], "output": ["passed"], "batch_by": "frontier"}
        ):
            selection = resolve_record_selection(**ALL_CHECKS).unwrap()
            (start, finish), _, (end, _) = processing_frontier(selection=selection).unwrap()
            assert isinstance(finish, ProcessorConfig)

            decisions = dispatch(finish, [start, end]).unwrap()

        assert decisions == {first.id: ("passed", None), last.id: ("passed", None)}
        assert read_records() == [first, other, last]

    @pytest.mark.parametrize(
        ("adapter", "executable"),
        [
            ({"kind": "command", "command": ["./missing"]}, "./missing"),
            ({"kind": "codex_cli", "prompt": "Assess."}, "codex"),
        ],
    )
    def test_reports_the_name_and_executable_of_the_selected_processor(
        self, adapter: dict[str, object], executable: str, project: PathInput, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PATH", str(project))
        batch = review_batch()
        with processors(
            other={"kind": "constant", "input": ["pending"], "output": ["passed"]},
            assess={**adapter, "input": ["review"], "output": ["passed"], "batch_by": "frontier"},
        ):
            selected = workspace.get().checks[batch[0].check].processors[ProcessorName("assess")]
            assert isinstance(selected, ProcessorConfig)

            (error,) = dispatch(selected, batch).unwrap_err()

        assert isinstance(error, ProcessorStartFailed)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert executable in error.reason

    @pytest.mark.parametrize(
        "action",
        [
            pytest.param(
                "return [ProcessorDecision(record_id=row.record_id, status='passed', report=None) for row in batch]",
                id="no-result",
            ),
            pytest.param("return Ok(None)", id="non-sequence"),
            pytest.param("return Err(1)", id="malformed-errors"),
            pytest.param(
                "return Err([ProcessorStartFailed(check='wrong', processor=name, record_id=7, reason='offline')])",
                id="wrong-check",
            ),
            pytest.param(
                "return Err([ProcessorStartFailed(check='review', processor='other', record_id=7, reason='offline')])",
                id="wrong-processor",
            ),
            pytest.param(
                "return Err([ProcessorStartFailed(check='review', processor=name, record_id=3, reason='offline')])",
                id="wrong-record",
            ),
            pytest.param(
                "return Ok([dict(record_id=row.record_id, status='passed', report=None) for row in batch])",
                id="raw-mapping",
            ),
            pytest.param(
                "return Ok([ProcessorDecision.model_construct(record_id=item.record_id, status='pending', "
                "report='unexpected') for item in batch])",
                id="pending-with-report",
            ),
        ],
    )
    def test_rejects_malformed_results_from_custom_processors(self, custom_processor: Path, action: str) -> None:
        custom_processor.write_text(custom_processor.read_text() + f"""
from llm_tool_cli.core.result import Err
from depmesh.processing.errors import ProcessorStartFailed

def run(name, processor, batch):
    {action}
""")
        with processors(assess=CUSTOM):
            selected = workspace.get().checks[BATCH[0].check].processors[NAME]
            assert isinstance(selected, ProcessorConfig)

            (error,) = dispatch(selected, BATCH).unwrap_err()

        assert isinstance(error, InvalidProcessorResponse)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert error.reason

    def test_propagates_a_typed_error_from_a_custom_processor(self, custom_processor: Path) -> None:
        custom_processor.write_text(custom_processor.read_text() + """
from llm_tool_cli.core.result import Err
from depmesh.processing.errors import ProcessorStartFailed

def run(name, processor, batch):
    row = batch[0]
    return Err([ProcessorStartFailed(check=row.check, processor=name, record_id=row.record_id, reason="offline")])
""")
        with processors(assess=CUSTOM):
            selected = workspace.get().checks[BATCH[0].check].processors[NAME]
            assert isinstance(selected, ProcessorConfig)

            (error,) = dispatch(selected, BATCH).unwrap_err()

        assert error == ProcessorStartFailed(
            check=BATCH[0].check, processor=NAME, record_id=BATCH[0].record_id, reason="offline"
        )

    @pytest.mark.parametrize(
        "implementation",
        [
            "def run(name, processor, batch): raise RuntimeError('assessment crashed')",
            "class Decisions(list):\n"
            "    def __iter__(self): raise RuntimeError('assessment crashed')\n"
            "def run(name, processor, batch): return Ok(Decisions())",
        ],
        ids=["run", "iteration"],
    )
    def test_reports_unexpected_custom_exceptions_with_the_selected_processor(
        self, custom_processor: Path, implementation: str
    ) -> None:
        custom_processor.write_text(custom_processor.read_text() + "\n" + implementation)
        with processors(assess=CUSTOM):
            selected = workspace.get().checks[BATCH[0].check].processors[NAME]
            assert isinstance(selected, ProcessorConfig)

            (error,) = dispatch(selected, BATCH).unwrap_err()

        assert isinstance(error, ProcessorExecutionFailed)
        assert (error.check, error.processor, error.record_id) == ("review", "assess", 7)
        assert "assessment crashed" in error.reason
