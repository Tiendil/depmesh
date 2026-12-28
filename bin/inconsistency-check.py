#!/usr/bin/env python3
"""Run one repository consistency cycle. Donna repeats it until the frontier is clear."""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess  # noqa: S404
import sys
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = Path(".session/inconsistency-check/depmesh")
CLI = ("mise", "run", "depmesh:cli", "--")
DEPMESH = (*CLI, "-p", "automation")
CHECKER = ("mise", "run", "check:consistency", "--")


class ExitCode(IntEnum):
    SUCCESS = 0
    CHECKER_FAILURE = 1
    INCONSISTENCY_FOUND = 10
    CONTINUE_CYCLE = 20


class Mode(StrEnum):
    INCREMENTAL = "incremental"
    STRICT = "strict"


class Status(StrEnum):
    PENDING = "pending"
    SUSPECTED = "suspected"
    INCONSISTENT = "inconsistent"
    CONSISTENT = "consistent"
    SKIPPED = "skipped"


class FileState(StrEnum):
    PRESENT = "present"
    MISSING = "missing"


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
    names = command("git", "diff", "--name-only", "-z", "--diff-filter=ACMR", merge_base, "--")
    return {f"@/{name}" for name in names.split("\0") if name}


Cell = dict[str, Any]


def parse_cells(output: str, expected: str) -> list[Cell]:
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


def checks(operation: str, *args: str, stdin: str | None = None) -> list[Cell]:
    output = command(*DEPMESH, "--cache-dir", str(CACHE_DIR), "checks", operation, *args, stdin=stdin)
    expected = "check_record" if operation == "query" else f"check_{operation}"
    cells = parse_cells(output, expected)
    if operation != "query" and len(cells) != 1:
        raise CheckerFailure(f"Expected one {expected} acknowledgement, received {len(cells)}")
    return cells


def mark(scope: tuple[str, ...], records: list[Cell], status: Status, report: str) -> int:
    ids = [arg for record in records for arg in ("--record", str(record["record_id"]))]
    result, = checks(
        "mark", status, *scope, *ids, "--if-current", "--status", records[0]["status"], "--report", "-", stdin=report
    )
    return result["records_changed"]


def finding_digest(record: Cell) -> str:
    """A record can receive a different report without changing its ID."""
    content = [record["source"], record["target"], record["report"]]
    return hashlib.sha256(json.dumps(content).encode("utf-8")).hexdigest()


def show_finding(record: Cell, mode: Mode, context: str) -> None:
    cache = ("--cache-dir", str(CACHE_DIR))
    identity = ("--context", context, "--record", str(record["record_id"]))
    print(f"record ID: {record['record_id']}\nsource: {record['source']}\ntarget: {record['target']}")
    inspect = (*CLI, "-p", "llm", *cache, "checks", "query", *identity)
    print(f"inspect command: {shlex.join(inspect)}")
    if (record["report"] or "").strip():
        dismiss = (*CHECKER, "--mode", mode, "dismiss", *identity, *cache, "--finding", finding_digest(record))
        print(f"dismiss command: {shlex.join(dismiss)}")
    else:
        retry = (
            *CLI, "-p", "llm", *cache, "checks", "mark", Status.PENDING, *identity,
            "--if-current", "--status", Status.INCONSISTENT,
        )
        print(f"requeue command: {shlex.join(retry)}")
    print("report:")
    print(record["report"] or "(no report)")


def inputs(record: Cell) -> tuple[Path, Path]:
    return (PROJECT_ROOT / record["source"].removeprefix("@/"), PROJECT_ROOT / record["target"].removeprefix("@/"))


def needs_rescan(output: str, ready: list[Cell]) -> bool:
    """Retry only if every error is stale or a failed assessment lost an input."""
    try:
        errors = parse_cells(output, "error")
    except (CheckerFailure, json.JSONDecodeError):
        return False
    records = {record["record_id"]: record for record in ready}
    for error in errors:
        if error.get("code") == "stale_record":
            continue
        if error.get("code") not in ("assessment_failed", "processor_failed"):
            return False
        record_id = error.get("record_id")
        if type(record_id) is not int or record_id not in records:
            return False
        try:
            for path in inputs(records[record_id]):
                path.stat()
        except FileNotFoundError:
            continue
        except OSError:
            return False
        return False
    return bool(errors)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=shlex.join(CHECKER), description=__doc__)
    parser.add_argument(
        "--mode", choices=list(Mode), type=Mode, default=Mode.INCREMENTAL,
        help="check changed targets (default) or all pairs independently of Git (strict)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("frontier", help="rescan and preview ready targets without starting Codex")
    commands.add_parser("self-check", help="exercise the coordinator with isolated records and simulated Codex")
    cycle = commands.add_parser(
        "run-cycle", help="run live Codex checks on the frontier (20 concurrent sessions by default)",
        description="Launch batches for five minutes and wait for active jobs. "
        "Exit 0 when clear, 10 on a finding or 20 to rescan and repeat.",
    )
    cycle.add_argument("--jobs", type=int, default=20, help="maximum concurrent sessions (default 20)")
    dismiss = commands.add_parser("dismiss", help="dismiss the entire finding only if it is still ready and unchanged")
    dismiss.add_argument("--record", type=int, required=True)
    dismiss.add_argument("--cache-dir", type=Path, required=True)
    dismiss.add_argument("--context", required=True)
    dismiss.add_argument("--finding", required=True, help="digest from the printed dismissal command")
    dismiss.add_argument("--reason", default="Dismissed after review.", help="replace the report with this reason")
    args = parser.parse_args(argv)
    if args.command == "run-cycle" and args.jobs < 1:
        cycle.error("--jobs must be positive")
    if args.command == "dismiss" and args.record < 1:
        dismiss.error("--record must be positive")
    return args


def execute(argv: list[str]) -> ExitCode:
    args = parse_args(argv)
    if args.command == "self-check":
        return self_check()

    base = comparison_base() if args.mode == Mode.INCREMENTAL else None
    context = f"{args.mode}:{base}" if base is not None else str(args.mode)
    check = f"{args.mode}_consistency"
    scope = ("--context", context, "--check", check)
    print(f"mode: {args.mode}")
    if base is not None:
        print(f"comparison base: {base}")
    print(f"check: {check}\ncontext: {context}\ncache directory: {CACHE_DIR}")
    if args.command == "dismiss" and (args.cache_dir != CACHE_DIR or args.context != context):
        print("Skipped dismissal. The original cache or context changed.")
        return ExitCode.SUCCESS

    # Unchanged pairs can carry precedence between changed targets. Always scan the full check.
    checks("scan", *scope)
    selection = scope
    paths = None
    if base is not None:
        targets = changed_targets(base)
        for target in targets:
            if "\n" in target or "\r" in target:
                raise CheckerFailure(f"Cannot pass a target with a line break to --files-from: {target!r}")
        selection += ("--files-from", "-", "--match", "target")
        paths = "\n".join(sorted(targets))  # Empty input selects nothing.
        print(f"requested targets: {len(targets)}")

    fields = "target" if args.command == "frontier" else "record_id,status,source,source_state,target,target_state,report"
    ready = checks(
        "query", *selection, "--frontier", "--fields", fields,
        "--status", Status.PENDING, "--status", Status.SUSPECTED, "--status", Status.INCONSISTENT, stdin=paths,
    )
    if args.command == "frontier":
        files = sorted({row["target"] for row in ready})
        print(f"frontier files: {len(files)}\nfrontier records: {len(ready)}")
        for path in files:
            print(f"- {path}")
        return ExitCode.SUCCESS

    # Match the ID only after computing the frontier with all unresolved predecessors.
    if args.command == "dismiss":
        for row in ready:
            if row["record_id"] != args.record:
                continue
            if row["status"] != Status.INCONSISTENT or finding_digest(row) != args.finding:
                break
            if mark(scope, [row], Status.CONSISTENT, args.reason):
                print(f"Dismissed record {args.record}.")
                return ExitCode.SUCCESS
        print(f"Skipped record {args.record}. The finding changed or is no longer eligible.")
        return ExitCode.SUCCESS

    if not ready:
        print("No unresolved records in the selected scope.")
        return ExitCode.SUCCESS
    missing: dict[Status, list[Cell]] = {}
    for row in ready:
        if row["status"] == Status.INCONSISTENT:
            show_finding(row, args.mode, context)
            return ExitCode.INCONSISTENCY_FOUND
        if FileState.MISSING in (row["source_state"], row["target_state"]):
            missing.setdefault(Status(row["status"]), []).append(row)
    if missing:
        for batch in missing.values():
            mark(scope, batch, Status.SKIPPED, "The source or target was missing at scan time.")
        print("Rescan after skipping missing inputs.")
        return ExitCode.CONTINUE_CYCLE

    return process(ready, selection, paths, args.jobs)


def process(ready: list[Cell], selection: tuple[str, ...], paths: str | None, jobs: int) -> ExitCode:
    """Check all ready inputs before starting any paid sessions."""
    for path in sorted({path for row in ready for path in inputs(row)}):
        try:
            if "\0" in path.read_text(encoding="utf-8"):
                raise CheckerFailure(f"Unsupported binary file: {path}")
        except UnicodeDecodeError as error:
            raise CheckerFailure(f"Unsupported non-UTF-8 file: {path}") from error
        except FileNotFoundError:
            print(f"Input disappeared: {path}. Rescan before continuing.")
            return ExitCode.CONTINUE_CYCLE

    try:
        result, = checks(
            "process", *selection, "--frontier", "--jobs", str(jobs),
            "--launch-window", "5m", "--stop-on", Status.INCONSISTENT, stdin=paths,
        )
    except CommandFailure as error:
        if not needs_rescan(error.stdout, ready):
            raise
        print("Assessment inputs changed. Rescan before continuing.")
        return ExitCode.CONTINUE_CYCLE

    outcome = ProcessOutcome(result["outcome"])
    if outcome == ProcessOutcome.BLOCKED:
        raise CheckerFailure(f"Processing needs manual decisions for records {result['record_ids']}")
    # Even a stop must pass the next cycle's fresh scan and frontier selection before presentation.
    print(f"Processing {outcome}. Rescan for unresolved work.")
    return ExitCode.CONTINUE_CYCLE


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
            self.target = self.root / "app.py"
            for name in ("rules.md", "app.py", "other.py"):
                (self.root / name).touch()

            executable = self.root / "codex"
            executable.write_text(
                f"#!{sys.executable}\n" + r"""
import json
import sys
from pathlib import Path

record, = json.loads(sys.stdin.read().splitlines()[-1])["records"]
with Path("calls").open("a") as log:
    print(record["target"], record["status"], file=log)
if record["target"] == "@/other.py":
    status, report = "consistent", None
elif record["status"] == "pending":
    status, report = "suspected", "## Candidate"
else:
    assert (record["status"], record["report"]) == ("suspected", "## Candidate")
    status, report = "inconsistent", "## Confirmed\n\n" + record["report"]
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
                "print('app.py\\nother.py\\nrules.md')", str(executable),
            ]
            config = self.root / "depmesh.toml"
            config.write_text(
                f"""version = 3
[file_selectors]
fixture = {json.dumps(selector)}
[filesets]
upstream = "@/*.spec"
rules = "@/rules.md"
apps = "@/app.py | @/other.py"
[relations.governs]
reverse_id = "governed_by"
rules = ["rules => apps", "upstream => rules"]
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
            self.changed = self.enterContext(mock.patch.object(module, "changed_targets", return_value={"@/app.py"}))

        def invoke(self, expected: int, *args: str) -> str:
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(execute(list(args)), expected, output.getvalue())
            return output.getvalue()

        def depmesh(self, *args: str) -> list[dict[str, Any]]:
            output = command(
                *DEPMESH, "--cache-dir", str(CACHE_DIR), "checks", *args, "--context", "incremental:test-base"
            )
            return [json.loads(line) for line in output.splitlines()]

        def dismissal(self) -> list[str]:
            finding = self.invoke(10, "run-cycle")
            self.assertIn("## Confirmed", finding)
            line, = [line for line in finding.splitlines() if line.startswith("dismiss command: ")]
            argv = shlex.split(line.removeprefix("dismiss command: "))
            self.assertEqual(argv[:len(CHECKER)], list(CHECKER))
            return argv[len(CHECKER):]

        def test_only_incremental_processors_compare_git_changes(self) -> None:
            checks = tomllib.loads(definitions)["checks"]
            for mode in Mode:
                for name in ("validate", "review"):
                    processor = checks[f"{mode}_consistency"]["processors"][name]
                    self.assertEqual(processor["kind"], "codex_cli")
                    prompt = processor["prompt"]
                    self.assertNotIn("consistency.toml", prompt)
                    self.assertNotIn("check:consistency", prompt)
                    if mode == Mode.INCREMENTAL:
                        self.assertRegex(prompt, r"(?i)merge[ -]base")
                        self.assertIn("HEAD", prompt)
                        self.assertRegex(prompt, r"(?s)\bmain\b.*\borigin/main\b")
                        self.assertRegex(prompt, r"\bstaged\b")
                        self.assertIn("unstaged", prompt)
                    else:
                        self.assertNotRegex(prompt, r"(?i)\bgit\b|merge[ -]base|\bHEAD\b|origin/main")

        def test_preview_and_empty_diff(self) -> None:
            with mock.patch.object(module, "command", wraps=command) as calls:
                preview = self.invoke(0, "frontier")
            self.assertIn("@/app.py", preview)
            self.assertNotIn("@/other.py", preview)
            scan, query = calls.call_args_list
            self.assertIn("scan", scan.args)
            self.assertIn("query", query.args)
            self.assertEqual(query.args[query.args.index("--fields") + 1], "target")
            self.changed.assert_called_once_with("test-base")
            self.changed.return_value = set()
            self.invoke(0, "run-cycle")
            self.assertFalse(self.calls.exists())
            self.assertCountEqual([row["status"] for row in self.depmesh("query")], ["pending", "pending"])

        def test_rejects_line_breaks_in_changed_targets(self) -> None:
            for path in ("@/a\nb", "@/a\rb"):
                self.changed.return_value = {path}
                with self.assertRaisesRegex(CheckerFailure, "line break"):
                    self.invoke(0, "frontier")

        def test_incremental_review_resumes_and_reports_only_on_the_next_cycle(self) -> None:
            failure = self.root / "fail-review"
            failure.touch()
            with self.assertRaisesRegex(CommandFailure, "Reviewer unavailable"):
                self.invoke(20, "run-cycle")
            pair, = self.depmesh("query", "--target", "@/app.py")
            self.assertEqual((pair["status"], pair["report"]), ("suspected", "## Candidate"))
            failure.unlink()
            with mock.patch.object(module, "command", wraps=command) as calls:
                output = self.invoke(20, "run-cycle", "--jobs", "3")
            self.assertNotIn("dismiss command:", output)
            scan, query, process = calls.call_args_list
            self.assertIn("scan", scan.args)
            self.assertIn("query", query.args)
            self.assertIn("process", process.args)
            self.assertIn("--frontier", process.args)
            for flag, value in (("--jobs", "3"), ("--launch-window", "5m"), ("--stop-on", "inconsistent")):
                self.assertEqual(process.args[process.args.index(flag) + 1], value)
            args = self.dismissal()
            self.assertEqual(args[args.index("--record") + 1], str(pair["record_id"]))
            self.invoke(0, *args, "--reason", "Reviewed")
            self.invoke(0, "run-cycle")
            self.assertEqual(self.calls.read_text().splitlines(), [
                "@/app.py pending", "@/app.py suspected", "@/app.py suspected",
            ])
            self.assertCountEqual(
                [(row["target"], row["status"], row["report"]) for row in self.depmesh("query")],
                [("@/app.py", "consistent", "Reviewed"), ("@/other.py", "pending", None)],
            )

        def test_strict_checks_all_targets_without_git(self) -> None:
            with mock.patch.object(module, "command", wraps=command) as calls:
                self.invoke(20, "--mode", "strict", "run-cycle")
            process = calls.call_args_list[-1].args
            self.assertEqual(process[process.index("--jobs") + 1], "20")
            self.assertCountEqual(self.calls.read_text().splitlines(), [
                "@/app.py pending", "@/app.py suspected", "@/other.py pending",
            ])
            self.assertIn("## Confirmed", self.invoke(10, "--mode", "strict", "run-cycle"))
            self.base.assert_not_called()
            self.changed.assert_not_called()

        def test_stale_dismissals_leave_the_finding_unchanged(self) -> None:
            self.invoke(20, "run-cycle")
            args = self.dismissal()
            for flag in ("--context", "--cache-dir"):
                stale = args.copy()
                stale[stale.index(flag) + 1] = "different"
                self.invoke(0, *stale)
            self.changed.return_value = set()
            self.invoke(0, *args)
            self.changed.return_value = {"@/app.py"}
            self.assertEqual(self.dismissal(), args)
            self.depmesh("mark", "inconsistent", "--record", args[args.index("--record") + 1], "--report", "Updated")
            self.invoke(0, *args)
            self.assertIn("Updated", self.invoke(10, "run-cycle"))

        def test_new_upstream_record_blocks_an_existing_finding_and_its_dismissal(self) -> None:
            self.invoke(0, "frontier")
            self.depmesh("mark", "inconsistent", "--target", "@/app.py", "--report", "## Confirmed")
            args = self.dismissal()

            (self.root / "upstream.spec").touch()
            self.changed.return_value.add("@/rules.md")
            self.invoke(0, *args)
            preview = self.invoke(0, "frontier")
            self.assertIn("@/rules.md", preview)
            self.assertNotIn("@/app.py", preview)
            saved, = self.depmesh("query", "--record", args[args.index("--record") + 1])
            self.assertEqual((saved["status"], saved["report"]), ("inconsistent", "## Confirmed"))
            self.assertFalse(self.calls.exists())

        def test_missing_files_are_skipped_before_processing(self) -> None:
            self.target.unlink()
            self.changed.return_value.add("@/other.py")
            self.invoke(20, "run-cycle")
            self.assertFalse(self.calls.exists())
            skipped, = self.depmesh("query", "--status", "skipped")
            self.assertEqual(skipped["target"], "@/app.py")
            self.assertIn("missing", skipped["report"].lower())
            self.target.touch()
            self.assertIn("@/app.py", self.invoke(0, "frontier"))

        def test_preflight_rejects_nontext_inputs(self) -> None:
            for data in (b"\x00", b"\xff"):
                self.target.write_bytes(data)
                with self.assertRaises(CheckerFailure):
                    self.invoke(20, "run-cycle")
            self.assertFalse(self.calls.exists())

        def test_disappeared_input_requires_a_rescan(self) -> None:
            original = command

            def lose_target(*args: str, stdin: str | None = None) -> str:
                output = original(*args, stdin=stdin)
                if "query" in args:
                    self.target.unlink()
                return output

            with mock.patch.object(module, "command", lose_target):
                self.invoke(20, "run-cycle")
            self.assertFalse(self.calls.exists())

        def test_blocked_and_failed_batches(self) -> None:
            original = command
            self.invoke(0, "frontier")
            pair, = self.depmesh("query", "--target", "@/app.py")
            record_id = pair["record_id"]

            def respond(*args: str, stdin: str | None = None) -> str:
                if "process" not in args:
                    return original(*args, stdin=stdin)
                if not errors:
                    return json.dumps(dict(type="check_process", outcome="blocked", record_ids=[record_id]))
                if disappear:
                    self.target.unlink()
                output = "\n".join(json.dumps(dict(type="error", code=code, record_id=record_id)) for code in errors)
                raise CommandFailure(subprocess.CompletedProcess(args, 3, output, ""))

            with mock.patch.object(module, "command", respond):
                errors, disappear = (), False
                with self.assertRaisesRegex(CheckerFailure, "manual decisions"):
                    self.invoke(20, "run-cycle")
                errors = ("stale_record",)
                self.invoke(20, "run-cycle")
                errors = ("stale_record", "assessment_failed")
                with self.assertRaises(CommandFailure):
                    self.invoke(20, "run-cycle")
                errors, disappear = ("assessment_failed",), True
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
