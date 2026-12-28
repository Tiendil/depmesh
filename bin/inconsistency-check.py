#!/usr/bin/env python3
"""Run one consistency cycle and pass the processing outcome to Donna."""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess  # noqa: S404
import sys
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = Path(".session/inconsistency-check/depmesh")
DEPMESH = ("mise", "run", "depmesh:cli", "--", "-p", "automation")


class ExitCode(IntEnum):
    SUCCESS = 0
    CHECKER_FAILURE = 1
    INCONSISTENCY_FOUND = 10
    CONTINUE_CYCLE = 20


class Mode(StrEnum):
    INCREMENTAL = "incremental"
    STRICT = "strict"


class ProcessOutcome(StrEnum):
    COMPLETED = "completed"
    STOPPED = "stopped"
    LIMITED = "limited"
    BLOCKED = "blocked"


class CheckerFailure(Exception):
    """The coordinator could not obtain a reliable assessment."""


class CommandFailure(CheckerFailure):
    def __init__(self, result: subprocess.CompletedProcess[str]) -> None:
        self.stdout = result.stdout
        super().__init__(
            f"{shlex.join(result.args)} exited with {result.returncode}\n{result.stdout}\n{result.stderr}".rstrip()
        )


def command(*args: str, stdin: str | None = None) -> str:
    result = subprocess.run(  # noqa: S603
        args, cwd=PROJECT_ROOT, input=stdin, encoding="utf-8", capture_output=True, check=False
    )
    if result.returncode:
        raise CommandFailure(result)
    return result.stdout


def comparison_base() -> str:
    """Keep the ref order in sync with both incremental prompts in depmesh.toml."""
    for ref in ("main", "origin/main"):
        if subprocess.run(  # noqa: S603
            ["git", "rev-parse", "--verify", "--quiet", ref], cwd=PROJECT_ROOT, stdout=subprocess.DEVNULL
        ).returncode == 0:
            return command("git", "merge-base", ref, "HEAD").strip()
    raise CheckerFailure("No comparison base exists among main, origin/main")


def changed_targets(merge_base: str) -> set[str]:
    names = command("git", "diff", "--name-only", "-z", "--diff-filter=ACDMR", merge_base, "--")
    return {f"@/{name}" for name in names.split("\0") if name}


def parse_cells(output: str, expected: str) -> list[dict[str, Any]]:
    cells = []
    for line in output.split("\n"):
        if not line:
            continue
        cell = json.loads(line)
        match cell:
            case {"type": "warning"}:
                print(f"Depmesh warning: {cell.get('message', cell)}", file=sys.stderr)
            case {"type": kind} if kind == expected:
                cells.append(cell)
            case _:
                raise CheckerFailure(f"Expected {expected}, received {cell!r}")
    return cells


def checks(operation: str, *args: str, stdin: str | None = None) -> dict[str, Any]:
    output = command(*DEPMESH, "--cache-dir", str(CACHE_DIR), "checks", operation, *args, stdin=stdin)
    cells = parse_cells(output, f"check_{operation}")
    if len(cells) != 1:
        raise CheckerFailure(f"Expected one check_{operation} acknowledgement, received {len(cells)}")
    return cells[0]


def execute(argv: list[str]) -> ExitCode:
    parser = argparse.ArgumentParser(prog="mise run check:consistency --", description=__doc__)
    parser.add_argument(
        "--mode", choices=list(Mode), type=Mode, default=Mode.INCREMENTAL,
        help="check changed targets (default) or all pairs independently of Git (strict)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("self-check", help="exercise the coordinator with isolated records and simulated Codex")
    cycle = commands.add_parser(
        "run-cycle", help="run live Codex checks (20 concurrent sessions by default)",
        description="Launch batches for five minutes and wait for active jobs. "
        "Exit 0 when clear, 10 on a finding or 20 to repeat the cycle.",
    )
    cycle.add_argument("--jobs", type=int, default=20, help="maximum concurrent sessions (default 20)")
    args = parser.parse_args(argv)
    if args.command == "self-check":
        return self_check()
    if args.jobs < 1:
        cycle.error("--jobs must be positive")

    base = comparison_base() if args.mode == Mode.INCREMENTAL else None
    context = f"{args.mode}:{base}" if base is not None else str(args.mode)
    check = f"{args.mode}_consistency"
    scope = ("--context", context, "--check", check)
    print(f"mode: {args.mode}")
    if base is not None:
        print(f"comparison base: {base}")
    print(f"check: {check}\ncontext: {context}\ncache directory: {CACHE_DIR}")

    # Unchanged pairs can carry precedence between changed targets. Always scan the full check.
    checks("scan", *scope)
    paths = None
    if base is not None:
        targets = changed_targets(base)
        for target in targets:
            if "\n" in target or "\r" in target:
                raise CheckerFailure(f"Cannot pass a target with a line break to --files-from: {target!r}")
        scope += ("--files-from", "-", "--match", "target")
        paths = "\n".join(sorted(targets))  # Empty input selects nothing.
        print(f"requested targets: {len(targets)}")

    try:
        result = checks(
            "process", *scope, "--frontier", "--jobs", str(args.jobs),
            "--launch-window", "5m", "--stop-on", "inconsistent", stdin=paths,
        )
    except CommandFailure as error:
        try:
            errors = parse_cells(error.stdout, "error")
        except (CheckerFailure, json.JSONDecodeError):
            errors = []
        if not errors or any(cell.get("code") != "stale_record" for cell in errors):
            raise
        print("Inputs changed during processing. Rescan before continuing.")
        return ExitCode.CONTINUE_CYCLE

    match ProcessOutcome(result["outcome"]):
        case ProcessOutcome.COMPLETED:
            print("No unresolved records in the selected scope.")
            return ExitCode.SUCCESS
        case ProcessOutcome.STOPPED:
            print("record IDs:", *result["record_ids"])
            return ExitCode.INCONSISTENCY_FOUND
        case ProcessOutcome.LIMITED:
            return ExitCode.CONTINUE_CYCLE
        case ProcessOutcome.BLOCKED:
            raise CheckerFailure(f"Processing needs manual decisions for records {result['record_ids']}")


def self_check() -> ExitCode:
    """Exercise the coordinator and the working-tree CLI without starting live Codex sessions."""
    import os
    import tomllib
    from contextlib import redirect_stdout
    from io import StringIO
    from tempfile import TemporaryDirectory
    from unittest import TestCase, TestLoader, TextTestRunner, mock

    module = sys.modules[__name__]
    session = PROJECT_ROOT / ".session"
    session.mkdir(exist_ok=True)
    source = (PROJECT_ROOT / "depmesh.toml").read_text(encoding="utf-8")
    definitions = source[source.index("[checks.incremental_consistency]"):]

    class CoordinatorTests(TestCase):
        def setUp(self) -> None:
            self.root = Path(self.enterContext(TemporaryDirectory(dir=session, prefix="consistency-self-check-")))
            self.calls = self.root / "calls"
            self.diff = "app.py\0"
            for name in ("rules.md", "app.py", "other.py"):
                (self.root / name).touch()

            executable = self.root / "codex"
            executable.write_text(
                f"#!{sys.executable}\n" + r"""
import json
import sys
from pathlib import Path

record, = json.loads(sys.stdin.read().splitlines()[-1])["records"]
target = Path(record["target"].removeprefix("@/"))
with Path("calls").open("a") as log:
    print(json.dumps(dict(record, data=target.read_bytes().hex() if target.exists() else None)), file=log)
if record["target"] == "@/other.py":
    status, report = "consistent", None
elif record["status"] == "pending":
    status, report = "suspected", "## Candidate"
else:
    status, report = "inconsistent", "## Confirmed"
if status == "inconsistent" and Path("fail-review").exists():
    response = dict(decisions=[], error="Reviewer unavailable.")
else:
    response = dict(decisions=[dict(record_id=record["record_id"], status=status, report=report)], error=None)
Path(sys.argv[sys.argv.index("--output-last-message") + 1]).write_text(json.dumps(response))
""",
                encoding="utf-8",
            )
            executable.chmod(0o700)
            self.enterContext(mock.patch.dict(os.environ, PATH=f"{self.root}{os.pathsep}{os.environ['PATH']}"))
            # Verify the executable inside Depmesh after mise and uv adjust PATH, on every scan.
            selector = [
                sys.executable, "-c",
                "import shutil, sys\nif shutil.which('codex') != sys.argv[1]: sys.exit('Unsafe Codex path')\n"
                "print('app.py\\nother.py')", str(executable),
            ]
            config = self.root / "depmesh.toml"
            config.write_text(
                f"""version = 3
[file_selectors]
fixture = {json.dumps(selector)}
[filesets]
rules = "@/rules.md"
apps = "@/app.py | @/other.py"
[relations.governs]
reverse_id = "governed_by"
rules = ["rules => apps"]
{definitions}
[checks.incremental_consistency.modes.default]
files = "fixture"
policy = "target"
[checks.strict_consistency.modes.default]
files = "fixture"
policy = "target"
""",
                encoding="utf-8",
            )
            self.enterContext(mock.patch.multiple(
                module, PROJECT_ROOT=self.root, CACHE_DIR=self.root / "cache",
                DEPMESH=(*DEPMESH, "--config", str(config)),
            ))
            self.base = self.enterContext(mock.patch.object(module, "comparison_base", return_value="test-base"))
            self.commands = mock.Mock(wraps=command)

            def run(*args: str, stdin: str | None = None) -> str:
                if args[:2] == ("git", "diff"):
                    self.assertIn("test-base", args)
                    self.assertIn("--diff-filter=ACDMR", args)
                    return self.diff
                return self.commands(*args, stdin=stdin)

            self.enterContext(mock.patch.object(module, "command", run))

        def invoke(self, expected: int, *args: str) -> str:
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(execute(list(args)), expected, output.getvalue())
            return output.getvalue()

        def records(self) -> list[dict[str, object]]:
            return [json.loads(line) for line in self.calls.read_text().splitlines()]

        def test_only_incremental_processors_compare_git_changes(self) -> None:
            checks = tomllib.loads(definitions)["checks"]
            for name in ("validate", "review"):
                incremental = checks["incremental_consistency"]["processors"][name]
                strict = checks["strict_consistency"]["processors"][name]
                for processor in (incremental, strict):
                    self.assertEqual(processor["kind"], "codex_cli")
                    self.assertNotIn("check:consistency", processor["prompt"])
                    self.assertNotIn("consistency.toml", processor["prompt"])
                prompt = incremental["prompt"]
                self.assertRegex(prompt, r"(?i)merge[ -]base")
                self.assertIn("HEAD", prompt)
                self.assertRegex(prompt, r"(?s)\bmain\b.*\borigin/main\b")
                self.assertRegex(prompt, r"\bstaged\b")
                self.assertIn("unstaged", prompt)
                self.assertNotRegex(strict["prompt"], r"(?i)\bgit\b|merge[ -]base|\bHEAD\b|origin/main")

        def test_empty_and_source_only_diffs_select_no_targets(self) -> None:
            for diff in ("", "rules.md\0"):
                self.diff = diff
                self.invoke(0, "run-cycle")
            self.assertEqual(self.commands.call_count, 4)
            self.assertFalse(self.calls.exists())

        def test_rejects_line_breaks_in_changed_targets(self) -> None:
            for diff in ("a\nb\0", "a\rb\0"):
                self.diff = diff
                with self.assertRaisesRegex(CheckerFailure, "line break"):
                    self.invoke(0, "run-cycle")

        def test_incremental_cycle_resumes_review_and_reports_the_stop_immediately(self) -> None:
            failure = self.root / "fail-review"
            failure.touch()
            with self.assertRaisesRegex(CommandFailure, "Reviewer unavailable"):
                self.invoke(10, "run-cycle")
            failure.unlink()
            self.commands.reset_mock()
            output = self.invoke(10, "run-cycle", "--jobs", "3")
            scan, process = self.commands.call_args_list
            self.assertIn("scan", scan.args)
            self.assertIn("process", process.args)
            self.assertIn("--frontier", process.args)
            for flag, value in (("--jobs", "3"), ("--launch-window", "5m"), ("--stop-on", "inconsistent")):
                self.assertEqual(process.args[process.args.index(flag) + 1], value)
            records = self.records()
            self.assertEqual({row["check"] for row in records}, {"incremental_consistency"})
            self.assertEqual([row["status"] for row in records], ["pending", "suspected", "suspected"])
            self.assertEqual(records[-1]["report"], "## Candidate")
            record_id, = {row["record_id"] for row in records}
            self.assertIn(f"record IDs: {record_id}", output.splitlines())

        def test_strict_checks_all_targets_without_git(self) -> None:
            self.invoke(10, "--mode", "strict", "run-cycle")
            scan, process = self.commands.call_args_list
            self.assertIn("scan", scan.args)
            self.assertEqual(process.args[process.args.index("--jobs") + 1], "20")
            records = self.records()
            self.assertEqual({row["check"] for row in records}, {"strict_consistency"})
            self.assertCountEqual([row["target"] for row in records], ["@/app.py", "@/app.py", "@/other.py"])
            self.base.assert_not_called()

        def test_processors_receive_deleted_binary_and_non_utf8_targets(self) -> None:
            self.diff = "other.py\0"
            target = self.root / "other.py"
            target.unlink()
            self.invoke(0, "run-cycle")
            for contents in (b"\x00", b"\xff"):
                target.write_bytes(contents)
                self.invoke(0, "run-cycle")
            self.assertEqual(
                [(row["target_state"], row["data"]) for row in self.records()],
                [("missing", None), ("present", "00"), ("present", "ff")],
            )

        def test_process_outcomes(self) -> None:
            def outcome(name: str, *ids: int) -> str:
                return json.dumps(dict(type="check_process", outcome=name, record_ids=ids))

            scan = '{"type":"check_scan"}'
            self.commands.side_effect = [
                scan, outcome("limited"), scan, outcome("stopped", 7, 9), scan, outcome("blocked", 7),
            ]
            self.invoke(20, "run-cycle")
            self.assertIn("record IDs: 7 9", self.invoke(10, "run-cycle").splitlines())
            with self.assertRaisesRegex(CheckerFailure, "manual decisions.*7"):
                self.invoke(10, "run-cycle")

        def test_only_stale_processing_errors_request_a_rescan(self) -> None:
            (self.root / "app.py").unlink()
            stale = "stale_record"
            for codes in ((stale,), ("assessment_failed",), ("processor_failed",), (stale, "assessment_failed")):
                output = "\n".join(json.dumps(dict(type="error", code=code, record_id=1)) for code in codes)
                failure = CommandFailure(subprocess.CompletedProcess(DEPMESH, 3, output, ""))
                self.commands.side_effect = ['{"type":"check_scan"}', failure]
                if codes == (stale,):
                    self.invoke(20, "run-cycle")
                else:
                    with self.assertRaises(CommandFailure):
                        self.invoke(20, "run-cycle")

    suite = TestLoader().loadTestsFromTestCase(CoordinatorTests)
    result = TextTestRunner(verbosity=2).run(suite)
    return ExitCode.SUCCESS if result.wasSuccessful() else ExitCode.CHECKER_FAILURE


if __name__ == "__main__":
    try:
        sys.exit(execute(sys.argv[1:]))
    except (CheckerFailure, OSError, ValueError, KeyError) as error:
        print(f"Consistency check failed: {error}", file=sys.stderr)
        sys.exit(ExitCode.CHECKER_FAILURE)
    except KeyboardInterrupt:
        print("Consistency check interrupted.", file=sys.stderr)
        sys.exit(ExitCode.CHECKER_FAILURE)
