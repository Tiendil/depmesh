from __future__ import annotations

from depmesh.cli.entities import _parse_artifact
from depmesh.domain.entities import ArtifactId


class TestParseArtifact:
    def test_success(self) -> None:
        assert _parse_artifact("./src/a.py") == ArtifactId("./src/a.py")
