#!/usr/bin/env python3
"""Run one consistency cycle and pass the processing outcome to Donna."""

from __future__ import annotations

import argparse
import json
import subprocess  # noqa: S404
import sys
from enum import IntEnum, StrEnum
from pathlib import Path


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


def process_exit(result: subprocess.CompletedProcess[str]) -> ExitCode:
    """Pass through the diagnostics and route only the processing outcome to Donna."""
    print(result.stdout, end="")
    cells = (json.loads(line) for line in result.stdout.split("\n") if line)
    messages = [cell for cell in cells if cell["type"] != "warning"]
    if result.returncode:
        if messages and all(cell["type"] == "error" and cell["code"] == "stale_record" for cell in messages):
            return ExitCode.CONTINUE_CYCLE
        return ExitCode.CHECKER_FAILURE

    if len(messages) != 1 or messages[0]["type"] != "check_process":
        raise ValueError("Expected one check_process result")
    message = messages[0]
    match ProcessOutcome(message["outcome"]):
        case ProcessOutcome.COMPLETED:
            return ExitCode.SUCCESS
        case ProcessOutcome.STOPPED:
            if not message["record_ids"]:
                raise ValueError("Processing stopped without record IDs")
            return ExitCode.INCONSISTENCY_FOUND
        case ProcessOutcome.LIMITED:
            return ExitCode.CONTINUE_CYCLE
        case ProcessOutcome.BLOCKED:
            return ExitCode.CHECKER_FAILURE


def execute(argv: list[str]) -> ExitCode:
    if argv == ["self-check"]:
        return self_check()
    parser = argparse.ArgumentParser(
        prog="mise run check:consistency --",
        description="Run one live Codex cycle for Donna.",
        epilog="Use 'self-check' alone to test the cycle without starting Codex.",
    )
    parser.add_argument("--mode", choices=list(Mode), type=Mode, required=True)
    parser.add_argument("--jobs", type=int, required=True, help="maximum concurrent Codex sessions")
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs must be positive")

    checks = (*DEPMESH, "--cache-dir", str(CACHE_DIR), "checks")
    check = f"{args.mode}_consistency"
    scope = ("--context", args.mode, "--check", check)
    print(f"check: {check}\ncontext: {args.mode}\ncache directory: {CACHE_DIR}", flush=True)

    # Unchanged pairs can carry precedence between changed targets. Always scan the full check.
    subprocess.run([*checks, "scan", *scope], cwd=PROJECT_ROOT, check=True)
    selection = ("--selector", "changed_targets", "--match", "target") if args.mode == Mode.INCREMENTAL else ()
    options = ("--jobs", str(args.jobs), "--launch-window", "5m", "--stop-on", "inconsistent")
    result = subprocess.run(
        [*checks, "process", *scope, *selection, *options],
        cwd=PROJECT_ROOT, encoding="utf-8", stdout=subprocess.PIPE,
    )
    return process_exit(result)


def self_check() -> ExitCode:
    """Exercise the cycle and the working-tree CLI without running Codex."""
    import os
    import tomllib
    from contextlib import redirect_stderr, redirect_stdout
    from io import StringIO
    from tempfile import TemporaryDirectory
    from unittest import TestCase, TestLoader, TestSuite, TextTestRunner, mock

    module = sys.modules[__name__]
    project = tomllib.loads((PROJECT_ROOT / "depmesh.toml").read_text(encoding="utf-8"))

    class TestProcessExit(TestCase):
        def test_outcomes_and_raw_output(self) -> None:
            for outcome, expected in (("completed", 0), ("stopped", 10), ("limited", 20), ("blocked", 1)):
                with self.subTest(outcome=outcome), redirect_stdout(StringIO()) as output:
                    ids = [7, 9] if outcome in ("stopped", "blocked") else []
                    message = json.dumps(dict(type="check_process", outcome=outcome, record_ids=ids))
                    raw = '{"type":"warning"}\n' + message + "\n"
                    self.assertEqual(process_exit(subprocess.CompletedProcess(DEPMESH, 0, raw)), expected)
                    self.assertEqual(output.getvalue(), raw)

        def test_only_stale_errors_request_another_cycle(self) -> None:
            stale = '{"type":"error","code":"stale_record"}\n'
            failed = '{"type":"error","code":"processor_failed"}\n'
            for errors, expected in (("", 1), (stale * 2, 20), (failed, 1), (stale + failed, 1)):
                with self.subTest(errors=errors), redirect_stdout(StringIO()) as output:
                    raw = '{"type":"warning"}\n' + errors
                    self.assertEqual(process_exit(subprocess.CompletedProcess(DEPMESH, 3, raw)), expected)
                    self.assertEqual(output.getvalue(), raw)

        def test_requires_one_process_result_on_success(self) -> None:
            with redirect_stdout(StringIO()), self.assertRaises(ValueError):
                process_exit(subprocess.CompletedProcess(DEPMESH, 0, '{"type":"warning"}\n'))

    class TestExecute(TestCase):
        def test_requires_mode_and_positive_jobs(self) -> None:
            with mock.patch.object(subprocess, "run") as run, redirect_stderr(StringIO()):
                for args in (["--jobs", "1"], ["--mode", "strict"], ["--mode", "strict", "--jobs", "0"]):
                    with self.subTest(args=args):
                        with self.assertRaises(SystemExit) as error:
                            execute(args)
                        self.assertEqual(error.exception.code, 2)
                run.assert_not_called()

        def test_full_scan_and_scoped_processing(self) -> None:
            checks = [*DEPMESH, "--cache-dir", str(CACHE_DIR), "checks"]
            options = ["--jobs", "3", "--launch-window", "5m", "--stop-on", "inconsistent"]
            selector = ["--selector", "changed_targets", "--match", "target"]
            for mode, selection in (("strict", []), ("incremental", selector)):
                with self.subTest(mode=mode), mock.patch.object(subprocess, "run") as run, redirect_stdout(StringIO()):
                    result = '{"type":"check_process","outcome":"completed"}'
                    run.return_value = subprocess.CompletedProcess(DEPMESH, 0, result)
                    self.assertEqual(execute(["--mode", mode, "--jobs", "3"]), 0)
                    scan, process = run.call_args_list
                    scope = ["--context", mode, "--check", f"{mode}_consistency"]
                    self.assertEqual(scan.args[0], [*checks, "scan", *scope])
                    self.assertEqual(process.args[0], [*checks, "process", *scope, *selection, *options])
                    self.assertNotIn("env", scan.kwargs)
                    self.assertNotIn("env", process.kwargs)

        def test_only_incremental_assessments_compare_git_changes(self) -> None:
            checks = project["checks"]
            for check in ("incremental_consistency", "strict_consistency"):
                for name in ("validate", "review"):
                    processor = checks[check]["processors"][name]
                    self.assertEqual(processor["kind"], "codex_cli")
                    self.assertIn("check_description", processor["prompt"])
            self.assertRegex(checks["incremental_consistency"]["description"], r"\bdirectly\b.*\blocal main\b")
            self.assertNotRegex(checks["strict_consistency"]["description"], r"(?i)\b(git|main)\b")

        def test_incremental_cycle_processes_only_changed_targets(self) -> None:
            session = PROJECT_ROOT / ".session"
            session.mkdir(exist_ok=True)
            root = Path(self.enterContext(TemporaryDirectory(dir=session, prefix="consistency-self-check-")))
            git = root / "git"
            git.write_text(
                '#!/bin/sh\n[ "$*" = "diff --name-only -z --diff-filter=ACDMR main --" ] && cat names\n',
                encoding="utf-8",
            )
            git.chmod(0o700)
            self.enterContext(mock.patch.dict(os.environ, PATH=f"{root}{os.pathsep}{os.environ['PATH']}"))
            # Reuse only the project selector. All processors in the isolated project are constants.
            selector = project["file_selectors"]["changed_targets"]
            for name in (b"a\nb\0", b"a\rb\0"):
                with self.subTest(name=name):
                    (root / "names").write_bytes(name)
                    result = subprocess.run(selector, cwd=root, capture_output=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(b"line break", result.stderr)

            config = root / "depmesh.toml"
            config.write_text(
                f"""version = 3
[file_selectors]
changed_targets = {json.dumps(selector)}
[filesets]
rules = "@/rules.md"
apps = '"@/two words.py" | @/unchanged.py'
[relations.governs]
reverse_id = "governed_by"
rules = ["rules => apps"]
[checks.incremental_consistency]
relation = "governs"
final_statuses = ["inconsistent"]
statuses = {{pending = "New", suspected = "Candidate", inconsistent = "Confirmed"}}
processors.validate = {{kind = "constant", input = ["pending"], output = ["suspected"]}}
processors.review = {{kind = "constant", input = ["suspected"], output = ["inconsistent"]}}
""",
                encoding="utf-8",
            )
            self.enterContext(mock.patch.multiple(
                module, PROJECT_ROOT=root, CACHE_DIR=root / "cache",
                DEPMESH=(*DEPMESH, "--config", str(config)),
            ))
            for names, expected in ((b"", 0), (b"rules.md\0", 0), (b"two words.py\0", 10)):
                with self.subTest(names=names), redirect_stdout(StringIO()) as output:
                    (root / "names").write_bytes(names)
                    self.assertEqual(execute(["--mode", "incremental", "--jobs", "2"]), expected, output.getvalue())

    suite = TestSuite(TestLoader().loadTestsFromTestCase(case) for case in (TestProcessExit, TestExecute))
    result = TextTestRunner(verbosity=2).run(suite)
    return ExitCode.SUCCESS if result.wasSuccessful() else ExitCode.CHECKER_FAILURE


if __name__ == "__main__":
    try:
        sys.exit(execute(sys.argv[1:]))
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, TypeError) as error:
        print(f"Consistency check failed: {error}", file=sys.stderr)
        sys.exit(ExitCode.CHECKER_FAILURE)
    except KeyboardInterrupt:
        print("Consistency check interrupted.", file=sys.stderr)
        sys.exit(ExitCode.CHECKER_FAILURE)
