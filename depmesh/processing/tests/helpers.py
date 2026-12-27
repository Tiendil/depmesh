import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from depmesh.checks.entities import CheckDefinition, CheckName
from depmesh.workspace import workspace


@contextmanager
def processors(**definitions: object) -> Iterator[None]:
    active = workspace.get()
    checks = dict(active.checks)
    for name in (CheckName("documentation"), CheckName("review")):
        checks[name] = CheckDefinition.model_validate(
            {
                "relation": checks[name].relation,
                "statuses": {
                    "pending": "No result.",
                    "review": "Needs review.",
                    "manual": "Needs a decision.",
                    "passed": "OK.",
                },
                "final_statuses": ["passed"],
                "processors": definitions,
            }
        )
    with workspace.scope(active.replace(checks=checks)):
        yield


def fake_codex(root: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    """Expose just this simulated Codex on PATH, using the test environment's interpreter."""
    executable = root / "codex"
    executable.write_text(
        f"#!{sys.executable}\n" """import os
import sys

args = sys.argv[1:]
prompt = sys.stdin.buffer.read().decode("utf-8")
schema = args[args.index("--output-schema") + 1]
response = args[args.index("--output-last-message") + 1]

def write_text(path, text):
    with open(path, "w", encoding="utf-8") as file:
        file.write(text)

""" + script,
        encoding="utf-8",
    )
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(root))
