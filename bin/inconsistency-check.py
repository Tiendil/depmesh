#!/usr/bin/env python3
"""Coordinate specification checks for Donna with the working-tree Depmesh CLI.

Both checks scan the full relation. Only incremental runs restrict the
frontier to targets changed since a Git comparison base.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess  # noqa: S404
import sys
import tomllib
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEPMESH = ("mise", "run", "depmesh:cli", "--", "-p", "automation")
CHECKER = ("mise", "run", "check:consistency", "--")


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


class Status(StrEnum):
    PENDING = "pending"
    SUSPECTED = "suspected"
    CONSISTENT = "consistent"
    INCONSISTENT = "inconsistent"
    SKIPPED = "skipped"


class FileState(StrEnum):
    PRESENT = "present"
    MISSING = "missing"


UNRESOLVED = (Status.PENDING, Status.SUSPECTED, Status.INCONSISTENT)
MISSING_INPUT = "The source or target was missing at scan time."


class CheckerFailure(Exception):
    """The coordinator could not obtain a reliable assessment."""


class CommandFailure(CheckerFailure):
    """Keep the original output available for structured Depmesh diagnostics."""

    def __init__(self, result: subprocess.CompletedProcess[str]) -> None:
        self.stdout = result.stdout
        super().__init__(
            f"{shlex.join(result.args)} exited with {result.returncode}\n{result.stdout}\n{result.stderr}".rstrip()
        )


@dataclass(frozen=True, slots=True)
class Config:
    runtime_dir: Path
    agent_jobs: int
    launch_window_seconds: int
    comparison_base_refs: tuple[str, ...] | None

    @property
    def mode(self) -> Mode:
        return Mode.INCREMENTAL if self.comparison_base_refs is not None else Mode.STRICT


@dataclass(frozen=True, slots=True)
class Run:
    config: Config
    merge_base: str | None

    @property
    def check(self) -> str:
        return f"{self.config.mode}_consistency"

    @property
    def context(self) -> str:
        """Incremental verdicts depend on the comparison base as well as the two files."""
        if self.merge_base is None:
            return self.config.mode
        return f"{self.config.mode}:{self.merge_base}"

    @property
    def cache_dir(self) -> Path:
        return self.config.runtime_dir / "depmesh"

    def current_targets(self) -> set[str] | None:
        """None includes every target. An empty diff includes none."""
        return changed_targets(self.merge_base) if self.merge_base is not None else None


@dataclass(frozen=True, slots=True)
class Record:
    record_id: int
    source: str
    target: str
    status: Status
    source_state: FileState
    target_state: FileState
    relation: str
    report: str | None

    @property
    def missing(self) -> bool:
        return FileState.MISSING in (self.source_state, self.target_state)


def string_list(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(item, str) and item for item in value):
        raise CheckerFailure(f"consistency.toml: {name} must be a nonempty list of nonempty strings")
    return tuple(value)


def positive_integer(value: Any, name: str) -> int:
    if type(value) is not int or value < 1:
        raise CheckerFailure(f"{name} must be a positive integer")
    return value


def load_config(mode: Mode | None) -> Config:
    try:
        with (PROJECT_ROOT / "consistency.toml").open("rb") as stream:
            settings = tomllib.load(stream)
        if settings["version"] != 2:
            raise CheckerFailure("consistency.toml: version must be 2")
        mode = mode or Mode(settings["mode"])
        directory = Path(settings["runtime_dir"])
        if directory.is_absolute() or ".." in directory.parts or not directory.parts:
            raise CheckerFailure("consistency.toml: runtime_dir must be a directory under the project root")
        return Config(
            runtime_dir=directory,
            agent_jobs=positive_integer(settings["agent_jobs"], "agent_jobs"),
            launch_window_seconds=positive_integer(settings["launch_window_seconds"], "launch_window_seconds"),
            comparison_base_refs=(
                string_list(settings["comparison_base_refs"], "comparison_base_refs")
                if mode == Mode.INCREMENTAL else None
            ),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise CheckerFailure(f"consistency.toml: invalid or missing setting: {error}") from error


def command(*args: str, stdin: str | None = None) -> str:
    result = subprocess.run(  # noqa: S603
        args, cwd=PROJECT_ROOT, input=stdin, encoding="utf-8", capture_output=True, check=False
    )
    if result.returncode:
        raise CommandFailure(result)
    return result.stdout


def comparison_base(refs: tuple[str, ...]) -> str:
    for ref in refs:
        if subprocess.run(  # noqa: S603
            ["git", "rev-parse", "--verify", "--quiet", ref], cwd=PROJECT_ROOT, stdout=subprocess.DEVNULL
        ).returncode == 0:
            return command("git", "merge-base", ref, "HEAD").strip()
    raise CheckerFailure(f"No comparison base exists among {', '.join(refs)}")


def artifact(path: str) -> str:
    relative = PurePosixPath(path.removeprefix("@/"))
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise CheckerFailure(f"Invalid project file: {path!r}")
    return f"@/{relative.as_posix()}"


def changed_targets(merge_base: str) -> set[str]:
    names = command("git", "diff", "--name-only", "-z", "--diff-filter=ACMR", merge_base, "--")
    return {f"@/{name}" for name in names.split("\0") if name}


def checks(run: Run, operation: str, *args: str, stdin: str | None = None) -> list[dict[str, Any]]:
    argv = [
        *DEPMESH, "--cache-dir", str(run.cache_dir), "checks", operation, *args,
        "--context", run.context, "--check", run.check,
    ]
    output = command(*argv, stdin=stdin)
    expected_type = "check_record" if operation == "query" else f"check_{operation}"
    cells = []
    for line in output.split("\n"):
        if not line:
            continue
        try:
            cell = json.loads(line)
        except json.JSONDecodeError as error:
            raise CheckerFailure(f"Invalid JSON from checks {operation}: {line!r}") from error
        if isinstance(cell, dict) and cell.get("type") == "warning":
            print(f"Depmesh warning: {cell.get('message', cell)}", file=sys.stderr)
            continue
        if not isinstance(cell, dict) or cell.get("type") != expected_type:
            raise CheckerFailure(f"Unexpected checks {operation} output: {cell!r}")
        cells.append(cell)
    if operation != "query" and len(cells) != 1:
        raise CheckerFailure(f"Expected one {expected_type} acknowledgement, received {len(cells)}")
    return cells


def scan_records(run: Run) -> None:
    """Scan the whole check and verify that the next invocation sees the same cache."""
    scan = checks(run, "scan")[0]
    summary = checks(run, "summary")[0]
    if scan["pairs"] != summary["pairs"]:
        raise CheckerFailure("The scan and summary disagree on the number of records. Check the shared cache.")


def record_filter(records: Sequence[Record]) -> list[str]:
    # Omitting all --record arguments would select the entire check.
    if not records:
        raise CheckerFailure("Cannot select an empty batch by record ID")
    return [argument for record in records for argument in ("--record", str(record.record_id))]


def mark(run: Run, records: list[Record], status: Status, report: str) -> bool:
    args = record_filter(records)
    cell = checks(
        run, "mark", status, "--if-current", "--status", records[0].status, *args, "--report", "-", stdin=report
    )[0]
    count = cell.get("records_changed")
    if type(count) is not int or not 0 <= count <= len(records):
        raise CheckerFailure(f"Invalid checks mark acknowledgement: {cell!r}")
    return count == len(records)


def selected_checks(run: Run, operation: str, targets: set[str] | None, *args: str) -> list[dict[str, Any]]:
    """Use the same target selection for preview and processing, including an empty diff."""
    if targets is None:
        return checks(run, operation, *args)
    for path in targets:
        if "\n" in path or "\r" in path:
            raise CheckerFailure(f"Cannot pass a target with a line break to --files-from: {path!r}")
    return checks(run, operation, "--files-from", "-", "--match", "target", *args, stdin="\n".join(sorted(targets)))


def unresolved_records(run: Run, cells: list[dict[str, Any]]) -> list[Record]:
    seen = set()
    records = []
    for cell in cells:
        try:
            record_id = positive_integer(cell["record_id"], "record_id")
            if cell["check"] != run.check or record_id in seen:
                raise CheckerFailure(f"Unexpected check or duplicate record ID: {cell!r}")
            seen.add(record_id)
            if any(not cell[name].startswith("@/") or artifact(cell[name]) != cell[name] for name in ("source", "target")):
                raise CheckerFailure(f"Invalid source or target in record {record_id}")
            status = Status(cell["status"])
            if status not in UNRESOLVED:
                raise CheckerFailure(f"Unexpected status for unresolved record {record_id}: {status}")
            records.append(
                Record(
                    record_id=record_id,
                    source=cell["source"],
                    target=cell["target"],
                    status=status,
                    source_state=FileState(cell["source_state"]),
                    target_state=FileState(cell["target_state"]),
                    relation=cell["relation"],
                    report=cell["report"],
                )
            )
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise CheckerFailure(f"Invalid Depmesh check record: {cell!r}") from error
    return records


def frontier(run: Run, targets: set[str] | None) -> list[Record]:
    """Ask Depmesh which unresolved records can run first."""
    args = ["--frontier"]
    for status in UNRESOLVED:
        args.extend(("--status", status))
    records = unresolved_records(run, selected_checks(run, "query", targets, *args))
    if targets is not None:
        for record in records:
            if record.target not in targets:
                raise CheckerFailure(f"Unexpected target in query result: {record.target!r}")
    return records


def inputs_available(records: Iterable[Record]) -> bool:
    """Check each distinct input once before starting assessments."""
    for path in dict.fromkeys(path for record in records for path in (record.source, record.target)):
        file = PROJECT_ROOT / path.removeprefix("@/")
        try:
            text = file.read_text(encoding="utf-8")
        except FileNotFoundError:
            return False
        except UnicodeDecodeError as error:
            raise CheckerFailure(f"Unsupported non-UTF-8 file: {path}") from error
        if "\0" in text:
            raise CheckerFailure(f"Unsupported binary file: {path}")
    return True


def input_disappeared(record: Record) -> bool:
    try:
        for path in (record.source, record.target):
            (PROJECT_ROOT / path.removeprefix("@/")).stat()
    except FileNotFoundError:
        return True
    return False


def finding_digest(record: Record) -> str:
    # Depmesh can replace a report without assigning a new record ID.
    contents = json.dumps([record.source, record.target, record.report]).encode("utf-8")
    return hashlib.sha256(contents).hexdigest()


def show_finding(run: Run, record: Record) -> ExitCode:
    dismiss = [
        *CHECKER, "--mode", run.config.mode, "dismiss",
        "--record", str(record.record_id), "--cache-dir", str(run.cache_dir), "--context", run.context,
        "--finding", finding_digest(record),
    ]
    print(f"record ID: {record.record_id}")
    print(f"source: {record.source}")
    print(f"target: {record.target}")
    print(f"relation: {record.relation}")
    print(f"dismiss command: {shlex.join(dismiss)}")
    print("report:")
    print(record.report or "(no report)")
    return ExitCode.INCONSISTENCY_FOUND


def needs_rescan(output: str, ready: list[Record]) -> bool:
    """Retry only if every failure is stale or a failed assessment lost an input."""
    records = {record.record_id: record for record in ready}
    retry = False
    for line in output.split("\n"):
        if not line:
            continue
        try:
            cell = json.loads(line)
        except json.JSONDecodeError:
            return False
        if not isinstance(cell, dict):
            return False
        if cell.get("type") == "warning":
            continue
        if cell.get("type") != "error":
            return False
        match cell.get("code"):
            case "stale_record":
                retry = True
            case "assessment_failed" | "processor_failed":
                record_id = cell.get("record_id")
                if type(record_id) is not int or record_id not in records or not input_disappeared(records[record_id]):
                    return False
                retry = True
            case _:
                return False
    return retry


def process_frontier(run: Run, ready: list[Record], jobs: int, targets: set[str] | None) -> ExitCode:
    if not ready:
        print("No unresolved records in the selected scope.")
        return ExitCode.SUCCESS
    missing: dict[Status, list[Record]] = defaultdict(list)
    for record in ready:
        if record.status == Status.INCONSISTENT:
            return show_finding(run, record)
        if record.missing:
            missing[record.status].append(record)
    if missing:
        for batch in missing.values():
            mark(run, batch, Status.SKIPPED, MISSING_INPUT)
        # A skip may expose another pair with a missing file on the initial processing frontier.
        print("Rescan after skipping missing inputs.")
        return ExitCode.CONTINUE_CYCLE
    if not inputs_available(ready):
        print("An input disappeared. Rescan before continuing.")
        return ExitCode.CONTINUE_CYCLE
    try:
        result = selected_checks(
            run, "process", targets, "--frontier", "--jobs", str(jobs),
            "--launch-window", f"{run.config.launch_window_seconds}s", "--stop-on", Status.INCONSISTENT,
        )[0]
    except CommandFailure as error:
        if not needs_rescan(error.stdout, ready):
            raise
        print("The assessment inputs changed. Rescan before continuing.")
        return ExitCode.CONTINUE_CYCLE

    match ProcessOutcome(result["outcome"]):
        case ProcessOutcome.BLOCKED:
            raise CheckerFailure(f"Processing needs manual decisions for records {result['record_ids']}")
        case ProcessOutcome.STOPPED:
            refs = run.config.comparison_base_refs
            if refs is not None and comparison_base(refs) != run.merge_base:
                print("The Git comparison base changed. Rescan before continuing.")
                return ExitCode.CONTINUE_CYCLE
            scan_records(run)
            refreshed = frontier(run, run.current_targets())
            findings = {r.record_id: r for r in refreshed if r.status == Status.INCONSISTENT}
            for record_id in result["record_ids"]:
                if record_id in findings:
                    return show_finding(run, findings[record_id])
            print("The finding is no longer current and eligible.")
        case ProcessOutcome.LIMITED | ProcessOutcome.COMPLETED:
            print(f"Processing {result['outcome']}. Rescan for unresolved work.")
    return ExitCode.CONTINUE_CYCLE


def dismiss(run: Run, ready: list[Record], record_id: int, finding: str, reason: str) -> None:
    for record in ready:
        if (
            record.record_id == record_id
            and record.status == Status.INCONSISTENT
            and finding_digest(record) == finding
        ):
            if mark(run, [record], Status.CONSISTENT, reason or "Dismissed after review."):
                print(f"Dismissed record {record_id}.")
                return
    print(f"Skipped record {record_id}. The finding is no longer current and eligible.")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=shlex.join(CHECKER),
        description="Check artifacts against governing specifications using Depmesh records. "
        "Incremental mode checks changes since the Git comparison base. "
        "Strict mode checks every applicable pair independently of Git.",
    )
    parser.add_argument("--mode", choices=list(Mode), type=Mode, help="override consistency.toml for this invocation only")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "frontier",
        help="refresh the cache and list targets with at least one ready record without starting Codex",
        description="Refresh the selected Depmesh cache and list targets with at least one ready record. "
        "Preview includes records with missing files. It starts no Codex jobs and records no results.",
    )
    cycle = commands.add_parser(
        "run-cycle",
        help="start live Codex checks (20 concurrent jobs by default, exit 10 on a finding or 20 to repeat)",
        description="Skip pairs with missing files. Run Codex on ready pairs and resume saved reviews. "
        "Launch work during the configured window, then wait for active jobs. "
        "Exit 0 when clear, 10 on a finding or 20 to repeat the cycle.",
    )
    cycle.add_argument("--agent-jobs", "--jobs", type=int, help="override the configured concurrency (default 20)")
    resolve = commands.add_parser(
        "dismiss",
        help="rescan and dismiss the entire reported record using the printed command",
        description="Use the command printed with the finding. Dismissal marks the entire record consistent, "
        "including every claim in its report. Changed or ineligible findings are skipped.",
    )
    resolve.add_argument("--record", type=int, required=True, help="numeric Depmesh record ID")
    resolve.add_argument("--cache-dir", type=Path, required=True, help="cache directory reported for the finding")
    resolve.add_argument("--context", required=True, help="check context reported for the finding")
    resolve.add_argument("--finding", required=True, help="digest of the reported endpoints and report")
    resolve.add_argument("--reason", default="", help="replace the report with a reason for dismissal")
    commands.add_parser("self-check", help="test the coordinator with isolated records and simulated agents")
    return parser.parse_args(argv)


def execute(argv: list[str]) -> ExitCode:
    args = parse_args(argv)
    if args.command == "self-check":
        return self_check()
    config = load_config(args.mode)
    jobs = config.agent_jobs
    if args.command == "run-cycle" and args.agent_jobs is not None:
        jobs = positive_integer(args.agent_jobs, "--agent-jobs")

    refs = config.comparison_base_refs
    run = Run(config, comparison_base(refs) if refs is not None else None)
    print(f"mode: {config.mode}")
    if run.merge_base is not None:
        print(f"comparison base: {run.merge_base}")
    print(f"check: {run.check}")
    print(f"context: {run.context}")
    print(f"cache directory: {run.cache_dir}")
    if args.command == "dismiss":
        positive_integer(args.record, "--record")
        if args.cache_dir != run.cache_dir:
            print("Skipped dismissal. The original cache no longer matches the active cache.")
            return ExitCode.SUCCESS
        if args.context != run.context:
            print("Skipped dismissal. The original context no longer matches the active context.")
            return ExitCode.SUCCESS

    scan_records(run)
    targets = run.current_targets()
    ready = frontier(run, targets)
    if args.command == "dismiss":
        dismiss(run, ready, args.record, args.finding, args.reason)
        return ExitCode.SUCCESS

    files = sorted({record.target for record in ready})
    print(f"requested targets: {len(targets) if targets is not None else 'all'}")
    print(f"frontier files: {len(files)}")
    print(f"frontier records: {len(ready)}")
    if args.command == "frontier":
        for path in files:
            print(f"- {path}")
        return ExitCode.SUCCESS
    return process_frontier(run, ready, jobs, targets)


def self_check() -> ExitCode:
    """Exercise the real CLI in a disposable cache. Never start the configured agents."""
    import os
    from contextlib import redirect_stdout
    from dataclasses import asdict, replace
    from io import StringIO
    from unittest import TestCase, TestLoader, TextTestRunner, mock

    module = sys.modules[__name__]
    session = PROJECT_ROOT / ".session"
    session.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=session, prefix="consistency-self-check-") as directory:
        root = Path(directory).relative_to(PROJECT_ROOT)
        config = replace(load_config(Mode.STRICT), runtime_dir=root)
        run = Run(config, None)
        branch = Run(replace(load_config(Mode.INCREMENTAL), runtime_dir=root), "test-base")
        sample = Record(
            7, "@/a", "@/b", Status.PENDING, FileState.PRESENT, FileState.PRESENT, "governs", None
        )

        def record_cell(record: Record) -> dict[str, Any]:
            return dict(asdict(record), check=branch.check)

        class CoordinatorTests(TestCase):
            def test_modes_and_contexts(self) -> None:
                self.assertIsNone(config.comparison_base_refs)
                self.assertTrue(branch.config.comparison_base_refs)
                self.assertEqual(run.cache_dir, root / "depmesh")
                self.assertEqual(branch.cache_dir, run.cache_dir)
                self.assertEqual(run.context, "strict")
                self.assertEqual(branch.context, "incremental:test-base")
                self.assertEqual(replace(branch, merge_base="different").context, "incremental:different")

            def test_scan_rejects_mismatched_count(self) -> None:
                with mock.patch.object(module, "checks", side_effect=[[{"pairs": 1}], [{"pairs": 0}]]):
                    with self.assertRaisesRegex(CheckerFailure, "scan and summary disagree"):
                        scan_records(run)

            def test_record_filter(self) -> None:
                records = [sample, replace(sample, record_id=8)]
                self.assertEqual(record_filter(records), ["--record", "7", "--record", "8"])
                with self.assertRaises(CheckerFailure):
                    record_filter([])

            def test_missing_records_advance_the_frontier_only_after_a_cycle(self) -> None:
                project = root / "frontier"
                project.mkdir()
                local = replace(branch, config=replace(branch.config, runtime_dir=project))
                path = project / "depmesh.toml"
                path.write_text(
                    """version = 3
[filesets]
a = "@/a"
b = "@/b"
c = "@/c"
x = "@/x"
bridge = "@/bridge"
outside = "@/outside"
missing = "@/missing"
absent = "@/absent"
[relations.governs]
reverse_id = "governed_by"
rules = [
    "a => b", "b => bridge", "bridge => c", "x => c", "outside => x",
    "missing => a", "missing => outside", "x => absent",
]
[checks.incremental_consistency]
relation = "governs"
final_statuses = ["inconsistent", "consistent", "skipped"]
statuses.inconsistent = "The changes introduced a confirmed contradiction with the specification."
statuses.pending = "The pair has no result yet."
statuses.suspected = "The candidate needs review."
statuses.consistent = "The changes introduced no confirmed contradiction with the specification."
statuses.skipped = "The checker skipped the pair and recorded the reason."
""",
                    encoding="utf-8",
                )
                for name in ("a", "b", "c", "x", "bridge", "outside"):
                    (project / name).touch()
                targets = {"@/a", "@/b", "@/absent"}
                with (
                    mock.patch.object(module, "DEPMESH", (*DEPMESH, "--config", str(path))),
                    mock.patch.object(module, "load_config", return_value=local.config),
                    mock.patch.object(module, "comparison_base", return_value=local.merge_base),
                    mock.patch.object(module, "changed_targets", return_value=targets | {"@/unrelated"}) as changed,
                    redirect_stdout(StringIO()) as output,
                ):
                    with mock.patch.object(module, "command", wraps=command) as invoke:
                        self.assertEqual(execute(["frontier"]), ExitCode.SUCCESS)
                    files = [line for line in output.getvalue().splitlines() if line.startswith("- ")]
                    self.assertEqual(files, ["- @/a", "- @/absent"])
                    self.assertIn(f"context: {local.context}", output.getvalue())
                    changed.assert_called_once_with(local.merge_base)
                    for call in invoke.call_args_list:
                        self.assertNotIn("mark", call.args)
                        self.assertNotIn("process", call.args)
                    query, = [call for call in invoke.call_args_list if "query" in call.args]
                    self.assertEqual(query.args[query.args.index("--files-from") + 1], "-")
                    self.assertEqual(query.args[query.args.index("--match") + 1], "target")
                    self.assertCountEqual(query.kwargs["stdin"].splitlines(), changed.return_value)
                    self.assertIn("--frontier", query.args)
                    self.assertNotIn("--record", query.args)
                    self.assertNotIn("--fields", query.args)

                    self.assertEqual(execute(["run-cycle"]), ExitCode.CONTINUE_CYCLE)
                    skipped = checks(local, "query", "--status", "skipped")
                    self.assertCountEqual(
                        [(cell["source"], cell["target"]) for cell in skipped],
                        [("@/missing", "@/a"), ("@/x", "@/absent")],
                    )
                    for cell in skipped:
                        self.assertIn("missing", cell["report"].lower())
                    self.assertEqual(checks(replace(local, merge_base="other"), "query"), [])

                    # The unselected bridge still carries precedence from b to c.
                    ready = frontier(local, targets | {"@/c"})
                    self.assertEqual([(r.source, r.target) for r in ready], [("@/a", "@/b"), ("@/x", "@/c")])

                    (project / "missing").touch()
                    scan_records(local)
                    pending, = frontier(local, targets)
                    self.assertEqual((pending.source, pending.target), ("@/missing", "@/a"))
                    self.assertEqual(pending.status, Status.PENDING)
                    self.assertNotIn(pending.record_id, [cell["record_id"] for cell in skipped])
                    (project / "missing").rename(project / "retired")
                    scan_records(local)
                    restored = checks(local, "query", "--status", "skipped")
                    self.assertCountEqual(
                        [(cell["record_id"], cell["report"]) for cell in restored],
                        [(cell["record_id"], cell["report"]) for cell in skipped],
                    )

            def test_empty_target_selection_never_queries_the_whole_check(self) -> None:
                with mock.patch.object(module, "command", return_value="") as query:
                    self.assertEqual(frontier(branch, set()), [])
                    self.assertIn("--files-from", query.call_args.args)
                    self.assertEqual(query.call_args.kwargs["stdin"], "")

            def test_rejects_line_breaks_before_querying_targets(self) -> None:
                with mock.patch.object(module, "checks") as query:
                    for path in ("@/a\nb", "@/a\r"):
                        with self.assertRaises(CheckerFailure):
                            frontier(branch, {path})
                    query.assert_not_called()

            def test_frontier_rejects_invalid_records(self) -> None:
                cell = record_cell(sample)
                for cells in (
                    [cell, cell],
                    [dict(cell, check="other")],
                    [dict(cell, target="@/other")],
                    [dict(cell, status="skipped")],
                    [dict(cell, status="unknown")],
                    [dict(cell, source_state="unknown")],
                    [dict(cell, target_state="unknown")],
                ):
                    with self.subTest(cells=cells), mock.patch.object(module, "checks", return_value=cells):
                        with self.assertRaises(CheckerFailure):
                            frontier(branch, {sample.target})

            def test_stale_dismissals(self) -> None:
                finding = replace(sample, status=Status.INCONSISTENT, report="## Original")
                args = [
                    "--mode", "incremental", "dismiss", "--record", str(finding.record_id),
                    "--finding", finding_digest(finding),
                ]
                with (
                    mock.patch.object(module, "load_config", return_value=branch.config),
                    mock.patch.object(module, "comparison_base", return_value=branch.merge_base),
                    mock.patch.object(module, "changed_targets", return_value={sample.target, "@/different"}) as changed,
                    mock.patch.object(module, "scan_records") as scan,
                    mock.patch.object(module, "checks") as query,
                    mock.patch.object(module, "mark") as update,
                    redirect_stdout(StringIO()),
                ):
                    for cache, context in (
                        (root / "old-cache", branch.context),
                        (branch.cache_dir, replace(branch, merge_base="prior").context),
                    ):
                        stale = [*args, "--cache-dir", str(cache), "--context", context]
                        self.assertEqual(execute(stale), ExitCode.SUCCESS)
                    scan.assert_not_called()
                    query.assert_not_called()
                    args.extend(["--cache-dir", str(branch.cache_dir), "--context", branch.context])
                    for replacement in (
                        replace(finding, record_id=8),
                        sample,
                        replace(finding, report="## Updated"),
                        replace(finding, source="@/different"),
                        replace(finding, target="@/different"),
                    ):
                        query.return_value = [record_cell(replacement)]
                        self.assertEqual(execute(args), ExitCode.SUCCESS)
                    query.return_value = []
                    changed.return_value = set()
                    self.assertEqual(execute(args), ExitCode.SUCCESS)
                    self.assertEqual(query.call_args.kwargs["stdin"], "")
                    update.assert_not_called()

            def test_dismissal_skips_a_finding_that_stopped_matching(self) -> None:
                finding = replace(sample, status=Status.INCONSISTENT, report="## Original")
                with (
                    mock.patch.object(module, "checks", return_value=[{"records_changed": 0}]) as update,
                    redirect_stdout(StringIO()) as output,
                ):
                    dismiss(run, [finding], finding.record_id, finding_digest(finding), "Reviewed")
                update.assert_called_once_with(
                    run, "mark", Status.CONSISTENT, "--if-current", "--status", Status.INCONSISTENT,
                    "--record", "7", "--report", "-", stdin="Reviewed",
                )
                self.assertIn("Skipped record 7", output.getvalue())

            def test_missing_inputs_are_skipped_before_processing(self) -> None:
                pending = replace(sample, source_state=FileState.MISSING)
                review = replace(sample, record_id=8, status=Status.SUSPECTED, target_state=FileState.MISSING)
                ready = [pending, review, replace(sample, record_id=9)]
                with (
                    mock.patch.object(module, "checks", return_value=[{"records_changed": 1}]) as invoke,
                    redirect_stdout(StringIO()),
                ):
                    self.assertEqual(process_frontier(run, ready, 2, None), ExitCode.CONTINUE_CYCLE)
                self.assertEqual(invoke.call_args_list, [
                    mock.call(
                        run, "mark", Status.SKIPPED, "--if-current", "--status", record.status,
                        "--record", str(record.record_id), "--report", "-", stdin=MISSING_INPUT,
                    )
                    for record in (pending, review)
                ])

            def test_preflight_rechecks_text_inputs(self) -> None:
                path = root / "strict-input"
                target = root / "strict-target"
                target.touch()
                record = replace(sample, source=f"@/{path}", target=f"@/{target}")
                with mock.patch.object(module, "checks") as invoke, redirect_stdout(StringIO()):
                    self.assertEqual(process_frontier(run, [record], 1, None), ExitCode.CONTINUE_CYCLE)
                    for contents, reason in ((b"\x00", "binary"), (b"\xff", "non-UTF-8")):
                        path.write_bytes(contents)
                        with self.assertRaisesRegex(CheckerFailure, reason):
                            process_frontier(run, [record], 1, None)
                    invoke.assert_not_called()

            def test_process_outcomes(self) -> None:
                with (
                    mock.patch.object(module, "inputs_available", return_value=True),
                    mock.patch.object(module, "checks") as invoke,
                    redirect_stdout(StringIO()),
                ):
                    for outcome in ("limited", "completed"):
                        invoke.return_value = [{"outcome": outcome, "record_ids": []}]
                        self.assertEqual(process_frontier(run, [sample], 3, None), ExitCode.CONTINUE_CYCLE)
                    invoke.return_value = [{"outcome": "blocked", "record_ids": [7]}]
                    with self.assertRaisesRegex(CheckerFailure, "manual decisions.*7"):
                        process_frontier(run, [sample], 3, None)

            def test_incremental_stop_requests_a_rescan_if_the_merge_base_changed(self) -> None:
                with (
                    mock.patch.object(module, "inputs_available", return_value=True),
                    mock.patch.object(module, "checks", return_value=[{"outcome": "stopped", "record_ids": [7]}]),
                    mock.patch.object(module, "comparison_base", return_value="new-base") as compare,
                    mock.patch.object(module, "scan_records") as scan,
                    redirect_stdout(StringIO()) as output,
                ):
                    self.assertEqual(process_frontier(branch, [sample], 1, {sample.target}), ExitCode.CONTINUE_CYCLE)
                compare.assert_called_once_with(branch.config.comparison_base_refs)
                scan.assert_not_called()
                self.assertNotIn("dismiss command", output.getvalue())

            def test_incremental_stop_rechecks_which_targets_changed(self) -> None:
                with (
                    mock.patch.object(module, "inputs_available", return_value=True),
                    mock.patch.object(
                        module, "checks", side_effect=[[{"outcome": "stopped", "record_ids": [7]}], []]
                    ) as invoke,
                    mock.patch.object(module, "comparison_base", return_value=branch.merge_base),
                    mock.patch.object(module, "changed_targets", return_value=set()) as changed,
                    mock.patch.object(module, "scan_records") as scan,
                    redirect_stdout(StringIO()) as output,
                ):
                    self.assertEqual(process_frontier(branch, [sample], 1, {sample.target}), ExitCode.CONTINUE_CYCLE)
                scan.assert_called_once_with(branch)
                changed.assert_called_once_with(branch.merge_base)
                process, query = invoke.call_args_list
                self.assertEqual((process.args[1], process.kwargs["stdin"]), ("process", sample.target))
                self.assertEqual((query.args[1], query.kwargs["stdin"]), ("query", ""))
                self.assertNotIn("dismiss command", output.getvalue())

            def test_reports_the_first_still_ready_finding_with_its_current_report(self) -> None:
                second = replace(sample, record_id=8, source="@/other")
                first_finding = replace(sample, status=Status.INCONSISTENT, report="## Updated report")
                second_finding = replace(second, status=Status.INCONSISTENT, report="## Other")
                with (
                    mock.patch.object(module, "inputs_available", return_value=True),
                    mock.patch.object(module, "checks", return_value=[{"outcome": "stopped", "record_ids": [7, 8]}]),
                    mock.patch.object(module, "scan_records"),
                    mock.patch.object(module, "frontier", return_value=[second_finding, first_finding]),
                    redirect_stdout(StringIO()) as output,
                ):
                    self.assertEqual(process_frontier(run, [sample, second], 2, None), ExitCode.INCONSISTENCY_FOUND)
                self.assertIn("## Updated report", output.getvalue())
                self.assertNotIn("## Other", output.getvalue())

            def test_stop_does_not_present_a_finding_after_it_loses_precedence(self) -> None:
                upstream = replace(sample, record_id=8, source="@/rule", target=sample.source)
                with (
                    mock.patch.object(module, "inputs_available", return_value=True),
                    mock.patch.object(module, "checks", return_value=[{"outcome": "stopped", "record_ids": [7]}]),
                    mock.patch.object(module, "scan_records") as scan,
                    mock.patch.object(module, "frontier", return_value=[upstream]),
                    redirect_stdout(StringIO()) as output,
                ):
                    self.assertEqual(process_frontier(run, [sample], 1, None), ExitCode.CONTINUE_CYCLE)
                scan.assert_called_once_with(run)
                self.assertNotIn("dismiss command", output.getvalue())

            def test_retries_only_stale_records_and_failures_with_disappeared_inputs(self) -> None:
                path = root / "survivor"
                path.touch()
                present = replace(sample, source=f"@/{path}", target=f"@/{path}")
                missing = replace(present, record_id=8, target=f"@/{root}/lost")
                stale = {"type": "error", "code": "stale_record", "record_id": 7}
                failed = {"type": "error", "code": "assessment_failed", "record_id": 8}
                for cells, retry in (
                    ([stale, {"type": "warning"}], True),
                    ([failed], True),
                    ([stale, dict(failed, code="processor_failed")], True),
                    ([stale, dict(failed, record_id=7)], False),
                    ([failed, dict(stale, code="processor_timed_out")], False),
                    ([dict(failed, record_id=99)], False),
                ):
                    stdout = "\n".join(map(json.dumps, cells))
                    failure = CommandFailure(subprocess.CompletedProcess(DEPMESH, 3, stdout, ""))
                    with (
                        self.subTest(cells=cells),
                        mock.patch.object(module, "inputs_available", return_value=True),
                        mock.patch.object(module, "checks", side_effect=failure),
                        redirect_stdout(StringIO()),
                    ):
                        if retry:
                            self.assertEqual(process_frontier(run, [present, missing], 2, None), ExitCode.CONTINUE_CYCLE)
                        else:
                            with self.assertRaises(CommandFailure):
                                process_frontier(run, [present, missing], 2, None)

            def test_strict_cycle_without_git(self) -> None:
                self.check_cycle(run)

            def test_incremental_cycle_excludes_unchanged_targets(self) -> None:
                self.check_cycle(branch)

            def check_cycle(self, active: Run) -> None:
                mode = active.config.mode
                targets = {"@/app.py"} if mode == Mode.INCREMENTAL else None
                project = (root / mode).resolve()
                project.mkdir()
                executable = project / "codex"
                executable.write_text(
                    f"#!{sys.executable}\n" + r"""
import json
import sys
import tomllib
from pathlib import Path

prompt = sys.stdin.read()
batch = json.loads(prompt.splitlines()[-1])
record, = batch["records"]
assert batch["check"] == record["check"] == f"{Path.cwd().name}_consistency"
assert batch["relation"] == "governs"
assert {"context", "check_context", "merge_base"}.isdisjoint(batch.keys() | record.keys())
processors = tomllib.loads(Path("depmesh.toml").read_text())["checks"][batch["check"]]["processors"]
role = "validate" if record["status"] == "pending" else "review"
assert processors[role]["prompt"] in prompt
assert (record["source"], record["target"]) == ("@/rules.md", "@/app.py")
assert sys.argv[1] == "exec" and "--ephemeral" in sys.argv
with Path("calls").open("a") as log:
    print(record["status"], file=log)
if record["status"] == "pending":
    assert record["report"] is None
    status, report = "suspected", "## Candidate"
else:
    assert (record["status"], record["report"]) == ("suspected", "## Candidate")
    status, report = "inconsistent", "## Confirmed\n\n" + record["report"]
response = dict(decisions=[dict(record_id=record["record_id"], status=status, report=report)], error=None)
if status == "inconsistent" and not Path("retry").exists():
    response = dict(decisions=[], error="Reviewer unavailable.")
Path(sys.argv[sys.argv.index("--output-last-message") + 1]).write_text(json.dumps(response))
""",
                    encoding="utf-8",
                )
                executable.chmod(0o700)
                self.enterContext(mock.patch.dict(os.environ, PATH=f"{project}{os.pathsep}{os.environ['PATH']}"))
                files = ["app.py"]
                if targets is not None:
                    files.append("unchanged.py")
                for name in ("rules.md", *files):
                    (project / name).touch()
                # Check the effective PATH inside the working-tree CLI after mise and uv adjust it.
                selector = [
                    sys.executable, "-c",
                    "import shutil, sys\nif shutil.which('codex') != sys.argv[1]: sys.exit('Unsafe Codex path')\n"
                    "print(*sys.argv[2:], sep='\\n')", str(executable), *files,
                ]
                source = (PROJECT_ROOT / "depmesh.toml").read_text(encoding="utf-8")
                definitions = source[source.index("[checks.incremental_consistency]"):]
                processors = tomllib.loads(definitions)["checks"][active.check]["processors"]
                self.assertEqual(set(processors), {"validate", "review"})
                for processor in processors.values():
                    self.assertEqual(processor["kind"], "codex_cli")
                    prompt = processor["prompt"].lower()
                    if targets is None:
                        for text in ("comparison base", "git ", "difft", "changed hunk", "changed file"):
                            self.assertNotIn(text, prompt)
                    else:
                        for text in (
                            "merge base", "comparison_base_refs", "difft", "--literal-pathspecs", "changed hunk",
                            "--find-renames", "pre-existing",
                        ):
                            self.assertIn(text, prompt)
                path = project / "depmesh.toml"
                path.write_text(
                    f"""version = 3
[file_selectors]
fixture = {json.dumps(selector)}
[filesets]
rules = "@/rules.md"
app = "@/*.py"
[relations.governs]
reverse_id = "governed_by"
rules = ["rules => app"]
{definitions}
[checks.{active.check}.modes.default]
files = "fixture"
policy = "target"
""",
                    encoding="utf-8",
                )
                self.enterContext(mock.patch.object(module, "DEPMESH", (*DEPMESH, "--config", str(path))))
                self.enterContext(mock.patch.object(module, "PROJECT_ROOT", project))
                self.enterContext(mock.patch.object(module, "load_config", return_value=active.config))
                compare = self.enterContext(mock.patch.object(module, "comparison_base", return_value=active.merge_base))
                changed = self.enterContext(mock.patch.object(module, "changed_targets", return_value=targets))
                calls = project / "calls"

                def invoke(*args: str) -> tuple[ExitCode, str]:
                    output = StringIO()
                    with redirect_stdout(output):
                        code = execute(list(args))
                    return code, output.getvalue()

                with mock.patch.object(module, "command", wraps=command) as commands:
                    code, preview = invoke("--mode", mode, "frontier")
                self.assertEqual(code, ExitCode.SUCCESS)
                self.assertEqual([line for line in preview.splitlines() if line.startswith("- ")], ["- @/app.py"])
                self.assertIn(f"context: {active.context}", preview)
                self.assertFalse(calls.exists())
                query, = [call for call in commands.call_args_list if "query" in call.args]
                if targets is None:
                    self.assertNotIn("comparison base", preview)
                    self.assertNotIn("--files-from", query.args)
                    self.assertNotIn("--match", query.args)
                else:
                    self.assertIn(f"comparison base: {active.merge_base}", preview)
                    self.assertEqual(query.kwargs["stdin"], "@/app.py")
                self.assertIn("--frontier", query.args)
                self.assertIn("pending", query.args)
                self.assertIn("suspected", query.args)
                self.assertIn("inconsistent", query.args)
                with self.assertRaises(CommandFailure) as caught:
                    invoke("--mode", mode, "run-cycle", "--jobs", "1")
                error = json.loads(caught.exception.stdout)
                self.assertEqual((error["code"], error["processor"]), ("assessment_failed", "review"))
                pair, = frontier(active, targets)
                self.assertEqual(
                    (pair.record_id, pair.status, pair.report), (error["record_id"], Status.SUSPECTED, "## Candidate")
                )
                self.assertEqual(calls.read_text().splitlines(), ["pending", "suspected"])

                (project / "retry").touch()
                with mock.patch.object(module, "checks", wraps=checks) as operations:
                    code, text = invoke("--mode", mode, "run-cycle", "--jobs", "3")
                self.assertEqual(
                    [call.args[1] for call in operations.call_args_list],
                    ["scan", "summary", "query", "process", "scan", "summary", "query"],
                )
                selection = ("--files-from", "-", "--match", "target") if targets is not None else ()
                process = operations.call_args_list[3]
                self.assertEqual(process.args, (
                    active, "process", *selection, "--frontier", "--jobs", "3", "--launch-window",
                    f"{active.config.launch_window_seconds}s", "--stop-on", "inconsistent",
                ))
                self.assertEqual(process.kwargs.get("stdin"), "@/app.py" if targets is not None else None)
                self.assertEqual(code, ExitCode.INCONSISTENCY_FOUND)
                self.assertIn(f"record ID: {pair.record_id}", text)
                self.assertIn("## Candidate", text)
                self.assertIn("## Confirmed", text)
                self.assertEqual(invoke("--mode", mode, "run-cycle"), (code, text))
                prefix = "dismiss command: "
                command_line = next(line[len(prefix):] for line in text.splitlines() if line.startswith(prefix))
                command_args = shlex.split(command_line)
                self.assertEqual(command_args[:len(CHECKER)], list(CHECKER))
                args = command_args[len(CHECKER):]
                self.assertEqual(args[args.index("--mode") + 1], mode)
                self.assertEqual(args[args.index("--context") + 1], active.context)
                self.assertEqual(args[args.index("--cache-dir") + 1], str(active.cache_dir))
                self.assertEqual(invoke(*args, "--reason", "Reviewed")[0], ExitCode.SUCCESS)
                self.assertEqual(invoke("--mode", mode, "run-cycle")[0], ExitCode.SUCCESS)
                self.assertEqual(calls.read_text().splitlines(), ["pending", "suspected", "suspected"])
                records = {cell["target"]: (cell["status"], cell["report"]) for cell in checks(active, "query")}
                expected = {"@/app.py": ("consistent", "Reviewed")}
                if targets is None:
                    compare.assert_not_called()
                    changed.assert_not_called()
                else:
                    expected["@/unchanged.py"] = ("pending", None)
                self.assertEqual(records, expected)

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
