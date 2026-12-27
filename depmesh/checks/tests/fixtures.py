import sys
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture
def custom_processor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Make an importable processor package and isolate the test's Python modules."""
    package = tmp_path / "depmesh_test_processors"
    package.mkdir()
    (package / "__init__.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    module = package / "review.py"
    module.write_text(
        """from llm_tool_cli.core.result import Ok

from depmesh.checks.entities import CheckReport, ProcessorConfig
from depmesh.processing.entities import ProcessorDecision


class Config(ProcessorConfig):
    reason: str


def run(name, processor, batch):
    return Ok([
        ProcessorDecision(
            record_id=record.record_id,
            status=processor.output[0],
            report=CheckReport(f"{name} {processor.reason} {record.source}"),
        )
        for record in reversed(batch)
    ])
""",
        encoding="utf-8",
    )
    try:
        yield module
    finally:
        sys.modules.pop("depmesh_test_processors.review", None)
        sys.modules.pop("depmesh_test_processors", None)
