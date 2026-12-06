from __future__ import annotations

from depmesh.discovery.artifacts import CaptureName
from depmesh.discovery.sources import DifferenceSourceConfig


class TestDifferenceSourceConfig:
    def test_variables__combines_child_variables(self) -> None:
        source = DifferenceSourceConfig.model_validate(
            {
                "type": "difference",
                "include": {"type": "list", "artifacts": ["@/{kind}/a.py"]},
                "exclude": {"type": "list", "artifacts": ["@/{kind}/{name}.py"]},
            }
        )

        assert source.variables() == {CaptureName("kind"), CaptureName("name")}
