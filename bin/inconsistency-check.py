#!/usr/bin/env python3
"""Coordinate specification checks for Donna with the working-tree Depmesh CLI.

Both configured checks scan the full relation. The coordinator selects targets
for this run and asks Depmesh for the frontier of their unresolved records.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess  # noqa: S404
import sys
import time
import tomllib
from collections import defaultdict
from collections.abc import Iterator, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from enum import IntEnum, StrEnum
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from threading import Event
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


class Status(StrEnum):
    PENDING = "pending"
    CONSISTENT = "consistent"
    INCONSISTENT = "inconsistent"


class AgentVerdict(StrEnum):
    CONSISTENT = "consistent"
    INCONSISTENT = "inconsistent"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    FAILED = "failed"


class CheckerFailure(Exception):
    """The coordinator could not obtain a reliable assessment."""


@dataclass(frozen=True, slots=True)
class Agent:
    cmd: tuple[str, ...]
    timeout_seconds: int
    prompt: str
    schema: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Config:
    mode: Mode
    runtime_dir: Path
    comparison_base_refs: tuple[str, ...]
    agent_jobs: int
    launch_window_seconds: int
    validator: Agent
    reviewer: Agent
    criteria: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Run:
    config: Config
    merge_base: str

    @property
    def check(self) -> str:
        return f"{self.config.mode}_consistency"

    @property
    def cache_dir(self) -> Path:
        # Docker mounts the repository. Pass the same relative directory to every CLI process.
        directory = self.config.runtime_dir / "depmesh" / self.check
        if self.config.mode == Mode.INCREMENTAL:
            # The comparison base affects the verdict but is absent from Depmesh's record identity.
            return directory / self.merge_base
        return directory


@dataclass(frozen=True, slots=True)
class ScannedRecord:
    record_id: int
    source: str
    target: str
    status: Status


@dataclass(frozen=True, slots=True)
class Record(ScannedRecord):
    relation: str
    relation_description: str
    check_description: str
    report: str | None


@dataclass(frozen=True, slots=True)
class Decision:
    status: Status
    report: str


def string_list(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(item, str) and item for item in value):
        raise CheckerFailure(f"consistency.toml: {name} must be a nonempty list of nonempty strings")
    return tuple(value)


def positive_integer(value: Any, name: str) -> int:
    if type(value) is not int or value < 1:
        raise CheckerFailure(f"{name} must be a positive integer")
    return value


def agent_verdicts(*, reviewer: bool) -> set[AgentVerdict]:
    if reviewer:
        return {AgentVerdict.CONFIRMED, AgentVerdict.REJECTED, AgentVerdict.FAILED}
    return {AgentVerdict.CONSISTENT, AgentVerdict.INCONSISTENT, AgentVerdict.FAILED}


def load_agent(settings: dict[str, Any], prompt: str, *, reviewer: bool) -> Agent:
    status_key = "review_status" if reviewer else "check_status"
    schema = settings["output_schema"]
    properties = schema["properties"]
    if (
        schema["type"] != "object"
        or set(schema["required"]) != {status_key, "report"}
        or properties[status_key]["type"] != "string"
        or set(properties[status_key]["enum"]) != agent_verdicts(reviewer=reviewer)
        or properties["report"]["type"] != "string"
    ):
        raise CheckerFailure(f"consistency.toml: invalid response schema for {status_key}")
    if not isinstance(prompt, str) or not prompt:
        raise CheckerFailure(f"consistency.toml: missing prompt for {status_key}")
    return Agent(
        cmd=string_list(settings["cmd"], "cmd"),
        timeout_seconds=positive_integer(settings["timeout_seconds"], "timeout_seconds"),
        prompt=prompt,
        schema=schema,
    )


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
        validator_prompt = settings["modes"][mode]["agent_validator"]["prompt"]["template"]
        reviewer = settings["agent_reviewer"]
        return Config(
            mode=mode,
            runtime_dir=directory,
            comparison_base_refs=string_list(settings["comparison_base_refs"], "comparison_base_refs"),
            agent_jobs=positive_integer(settings["agent_jobs"], "agent_jobs"),
            launch_window_seconds=positive_integer(settings["launch_window_seconds"], "launch_window_seconds"),
            validator=load_agent(settings["agent_validator"], validator_prompt, reviewer=False),
            reviewer=load_agent(reviewer, reviewer["prompt"]["template"], reviewer=True),
            criteria=string_list(settings["criteria"]["common"], "criteria.common"),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise CheckerFailure(f"consistency.toml: invalid or missing setting: {error}") from error


def command(*args: str, stdin: str | None = None) -> str:
    result = subprocess.run(  # noqa: S603
        args, cwd=PROJECT_ROOT, input=stdin, encoding="utf-8", capture_output=True, check=False
    )
    if result.returncode:
        raise CheckerFailure(
            f"{shlex.join(args)} exited with {result.returncode}\n{result.stdout}\n{result.stderr}".rstrip()
        )
    return result.stdout


def comparison_base(config: Config) -> str:
    for ref in config.comparison_base_refs:
        if subprocess.run(  # noqa: S603
            ["git", "rev-parse", "--verify", "--quiet", ref], cwd=PROJECT_ROOT, stdout=subprocess.DEVNULL
        ).returncode == 0:
            return command("git", "merge-base", ref, "HEAD").strip()
    raise CheckerFailure(f"No comparison base exists among {', '.join(config.comparison_base_refs)}")


def artifact(path: str) -> str:
    if Path(path).is_absolute():
        try:
            path = Path(path).relative_to(PROJECT_ROOT).as_posix()
        except ValueError as error:
            raise CheckerFailure(f"File outside the project: {path}") from error
    relative = PurePosixPath(path.removeprefix("@/"))
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise CheckerFailure(f"Invalid project file: {path!r}")
    return f"@/{relative.as_posix()}"


def changed_targets(merge_base: str) -> set[str]:
    names = command("git", "diff", "--name-only", "-z", "--diff-filter=ACMR", merge_base, "--")
    return {f"@/{name}" for name in names.split("\0") if name}


def checks(run: Run, operation: str, *args: str, report: str | None = None) -> list[dict[str, Any]]:
    argv = [*DEPMESH, "--cache-dir", str(run.cache_dir), "checks", operation, *args, "--check", run.check]
    if report is not None:
        argv.extend(("--report", "-"))
    output = command(*argv, stdin=report)
    expected_type = {"scan": "check_scan", "query": "check_record", "mark": "check_mark"}[operation]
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


def scan_records(run: Run) -> list[ScannedRecord]:
    """Verify the entire scan before excluding pairs with missing files."""
    summary = checks(run, "scan")[0]
    cells = checks(run, "query", "--fields", "check,record_id,source,source_state,target,target_state,status")
    if summary.get("pairs") != len(cells):
        raise CheckerFailure("The scan and query disagree on the number of records. Check the shared cache.")
    return [record for record, _ in present_records(run, cells)]


def present_records(run: Run, cells: list[dict[str, Any]]) -> Iterator[tuple[ScannedRecord, dict[str, Any]]]:
    """Validate the fields shared by the scan projection and the full frontier."""
    seen = set()
    for cell in cells:
        try:
            record_id = positive_integer(cell["record_id"], "record_id")
            if cell["check"] != run.check or record_id in seen:
                raise CheckerFailure(f"Unexpected check or duplicate record ID: {cell!r}")
            seen.add(record_id)
            states = {cell["source_state"], cell["target_state"]}
            if not states <= {"present", "missing"}:
                raise CheckerFailure(f"Invalid file states in record {record_id}")
            if "missing" in states:
                continue
            if any(not cell[name].startswith("@/") or artifact(cell[name]) != cell[name] for name in ("source", "target")):
                raise CheckerFailure(f"Invalid source or target in record {record_id}")
            yield ScannedRecord(record_id, cell["source"], cell["target"], Status(cell["status"])), cell
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise CheckerFailure(f"Invalid Depmesh check record: {cell!r}") from error


def record_filter(records: Sequence[ScannedRecord]) -> list[str]:
    # Omitting all --record arguments would select the entire check.
    if not records:
        raise CheckerFailure("Cannot select an empty batch by record ID")
    return [argument for record in records for argument in ("--record", str(record.record_id))]


def mark(run: Run, records: list[Record], decision: Decision) -> bool:
    ids = record_filter(records)
    cell = checks(run, "mark", decision.status, "--status", records[0].status, *ids, report=decision.report or None)[0]
    count = cell.get("records_changed")
    if type(count) is not int or not 0 <= count <= len(records):
        raise CheckerFailure(f"Invalid checks mark acknowledgement: {cell!r}")
    return count == len(records)


def select_targets(run: Run, records: list[ScannedRecord], *, remember: bool, extra: tuple[str, ...] = ()) -> set[str]:
    eligible = {record.target for record in records}
    selected = set() if extra else changed_targets(run.merge_base) & eligible
    if run.config.mode == Mode.INCREMENTAL:
        return selected

    # A full scan also queues files outside this workflow. Only strict runs and
    # explicit requests add eligible targets to the remembered scope.
    path = PROJECT_ROOT / run.config.runtime_dir / "strict-targets.json"
    previous = set()
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(saved, list) or not all(isinstance(item, str) for item in saved):
            raise CheckerFailure(f"Invalid strict target list: {path}")
        previous.update(saved)

    requested = {artifact(name) for name in extra}
    if invalid := requested - eligible:
        raise CheckerFailure(f"No present strict check pair for: {', '.join(sorted(invalid))}")
    targets = (selected | previous | requested) & eligible
    if remember and targets != previous:
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as directory:
            pending = Path(directory) / path.name
            pending.write_text(json.dumps(sorted(targets), ensure_ascii=False) + "\n", encoding="utf-8")
            pending.replace(path)
    return targets


def frontier(run: Run, records: list[ScannedRecord], targets: set[str]) -> list[Record]:
    """Let Depmesh find the ready records among the selected targets with present endpoints."""
    eligible = [record for record in records if record.target in targets]
    if not eligible:
        return []
    cells = checks(
        run, "query", "--frontier", "--status", Status.PENDING, "--status", Status.INCONSISTENT,
        *record_filter(eligible),
    )
    expected = set(eligible)
    ready = []
    for record, cell in present_records(run, cells):
        if record not in expected:
            raise CheckerFailure("The frontier contains a record outside the scanned selection.")
        try:
            ready.append(
                Record(
                    record_id=record.record_id,
                    source=record.source,
                    target=record.target,
                    status=record.status,
                    relation=cell["relation"],
                    relation_description=cell["relation_description"] or "",
                    check_description=cell["check_description"] or "",
                    report=cell["report"],
                )
            )
        except KeyError as error:
            raise CheckerFailure(f"Invalid Depmesh check record: {cell!r}") from error
    return ready


def prompt_for(run: Run, record: Record, agent: Agent, candidate: str | None) -> str:
    diff = shlex.join(
        ["git", "--no-pager", "--literal-pathspecs", "diff", run.merge_base, "--", record.target.removeprefix("@/")]
    )
    fence = "`" * 3
    if candidate is not None:
        while fence in candidate:
            fence += "`"
    return agent.prompt.format(
        mode=run.config.mode,
        check=run.check,
        check_description=record.check_description,
        relation=record.relation,
        relation_description=record.relation_description,
        source=record.source,
        target=record.target,
        merge_base=run.merge_base,
        diff_command=f'GIT_EXTERNAL_DIFF="difft --display=inline --color=never --context=6" {diff}',
        criteria="\n".join(f"- {item}" for item in run.config.criteria),
        validator_report=f"Validator candidate\n{fence}\n{candidate}\n{fence}" if candidate is not None else "",
    )


def parse_response(output: str, *, reviewer: bool) -> Decision:
    key = "review_status" if reviewer else "check_status"
    try:
        result = json.loads(output)
        if not isinstance(result, dict) or set(result) != {key, "report"} or not isinstance(result["report"], str):
            raise ValueError(f"expected only {key} and a text report")
        verdict = AgentVerdict(result[key])
        if verdict not in agent_verdicts(reviewer=reviewer):
            raise ValueError(f"{verdict} is invalid for {key}")
        report = result["report"]
        if verdict == AgentVerdict.FAILED:
            if not report.strip():
                raise ValueError("a failed assessment needs a reason")
            raise CheckerFailure(f"Agent could not complete its assessment: {report}")
        if verdict == AgentVerdict.CONSISTENT:
            if report:
                raise ValueError("a consistent validator result requires an empty report")
        elif not any(line.startswith("## ") for line in report.splitlines()):
            raise ValueError("the report needs a Markdown heading starting with '## '")
        finding = verdict in {AgentVerdict.INCONSISTENT, AgentVerdict.CONFIRMED}
        status = Status.INCONSISTENT if finding else Status.CONSISTENT
        return Decision(status, report)
    except (TypeError, ValueError) as error:
        raise CheckerFailure(f"Malformed agent response for {key}: {error}\n{output}") from error


def run_agent(run: Run, record: Record, cancelled: Event, candidate: str | None = None) -> Decision:
    reviewer = candidate is not None
    agent = run.config.reviewer if reviewer else run.config.validator
    role = "reviewer" if reviewer else "validator"
    subject = f"{role} for record {record.record_id} ({record.source} -> {record.target})"
    directory = PROJECT_ROOT / run.config.runtime_dir
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory, prefix=f"{role}-{record.record_id}-") as workdir:
        path = Path(workdir)
        schema = path / "schema.json"
        output = path / "result.json"
        prompt = path / "prompt.md"
        diagnostics = path / "diagnostics.txt"
        schema.write_text(json.dumps(agent.schema), encoding="utf-8")
        prompt.write_text(prompt_for(run, record, agent, candidate), encoding="utf-8")
        args = [
            arg.format(project_root=PROJECT_ROOT, schema_path=schema, output_path=output)
            for arg in agent.cmd
        ]
        if cancelled.is_set():
            raise CheckerFailure("Agent check cancelled")
        with prompt.open("rb") as source, diagnostics.open("wb") as log:
            with subprocess.Popen(  # noqa: S603
                args, cwd=PROJECT_ROOT, stdin=source, stdout=log, stderr=subprocess.STDOUT
            ) as process:
                deadline = time.monotonic() + agent.timeout_seconds
                while process.poll() is None:
                    if cancelled.wait(0.1) or time.monotonic() >= deadline:
                        process.kill()
                        if cancelled.is_set():
                            raise CheckerFailure("Agent check cancelled")
                        raise CheckerFailure(f"{subject} timed out after {agent.timeout_seconds} seconds")
        if process.returncode or not output.is_file():
            details = diagnostics.read_text(encoding="utf-8", errors="replace")
            raise CheckerFailure(f"{subject} failed to produce a result (exit {process.returncode})\n{details}")
        try:
            return parse_response(output.read_text(encoding="utf-8"), reviewer=reviewer)
        except CheckerFailure as error:
            raise CheckerFailure(f"{subject}: {error}") from error


def assess(run: Run, record: Record, cancelled: Event) -> Decision | None:
    for path in (record.source, record.target):
        try:
            text = (PROJECT_ROOT / path.removeprefix("@/")).read_text(encoding="utf-8")
        except FileNotFoundError:
            # The next scan resolves the missing file. No verdict is valid for this record.
            return None
        except UnicodeDecodeError as error:
            raise CheckerFailure(f"Unsupported non-UTF-8 file: {path}") from error
        if "\0" in text:
            raise CheckerFailure(f"Unsupported binary file: {path}")

    validation = run_agent(run, record, cancelled)
    if validation.status == Status.CONSISTENT:
        return validation
    review = run_agent(run, record, cancelled, validation.report)
    outcome = AgentVerdict.CONFIRMED if review.status == Status.INCONSISTENT else AgentVerdict.REJECTED
    return Decision(
        review.status,
        f"## Reviewer {outcome} the validator candidate\n\n{review.report.strip()}"
        f"\n\n## Validator candidate report\n\n{validation.report.strip()}",
    )


def record_decisions(run: Run, decisions: dict[Record, Decision]) -> bool:
    """Rescan before marking. Only unchanged, still-pending record IDs may receive results."""
    if run.config.mode == Mode.INCREMENTAL and comparison_base(run.config) != run.merge_base:
        return False

    current = scan_records(run)
    targets = select_targets(run, current, remember=False)
    by_id = {record.record_id: record for record in frontier(run, current, targets)}
    batches: dict[Decision, list[Record]] = defaultdict(list)
    fresh = True
    for record, decision in decisions.items():
        if by_id.get(record.record_id) == record:
            batches[decision].append(record)
        else:
            fresh = False

    # Only the coordinator writes. Equal verdicts share one CLI startup and one transaction.
    for decision, batch in batches.items():
        if not mark(run, batch, decision):
            fresh = False
    return fresh


def finding_digest(record: Record) -> str:
    # Depmesh can replace a report without assigning a new record ID.
    contents = json.dumps([record.source, record.target, record.report]).encode("utf-8")
    return hashlib.sha256(contents).hexdigest()


def show_finding(run: Run, record: Record) -> ExitCode:
    dismiss = [
        *CHECKER, "--mode", run.config.mode, "dismiss",
        "--record", str(record.record_id), "--cache-dir", str(run.cache_dir),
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


def process_frontier(run: Run, ready: list[Record], jobs: int) -> ExitCode:
    if not ready:
        print("No unresolved records in the selected scope.")
        return ExitCode.SUCCESS
    for record in ready:
        if record.status == Status.INCONSISTENT:
            return show_finding(run, record)

    remaining = iter(ready)
    cancelled = Event()
    stale = False
    findings = {}
    decisions = {}
    active = {}
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        # Leave time in Donna's action for the last validator and reviewer to finish.
        deadline = time.monotonic() + run.config.launch_window_seconds
        try:
            while True:
                while not (stale or findings) and len(active) < jobs and time.monotonic() < deadline:
                    record = next(remaining, None)
                    if record is None:
                        break
                    active[pool.submit(assess, run, record, cancelled)] = record
                if not active:
                    break
                finished, _ = wait(active, return_when=FIRST_COMPLETED)
                for future in finished:
                    record = active.pop(future)
                    decision = future.result()
                    if decision is None:
                        stale = True
                    else:
                        decisions[record] = decision
                        if decision.status == Status.INCONSISTENT:
                            findings[record] = decision

                if decisions and (not active or (not findings and len(decisions) >= jobs)):
                    if not record_decisions(run, decisions):
                        stale = True
                    decisions.clear()
        finally:
            cancelled.set()

    if stale:
        print("The checked records or selection changed. Rescan before continuing.")
    elif findings:
        first = next(record for record in ready if record in findings)
        return show_finding(run, replace(first, status=Status.INCONSISTENT, report=findings[first].report))
    else:
        print("Cycle completed. Rescan for unresolved work.")
    return ExitCode.CONTINUE_CYCLE


def dismiss(run: Run, ready: list[Record], record_id: int, finding: str, reason: str) -> None:
    for record in ready:
        if (
            record.record_id == record_id
            and record.status == Status.INCONSISTENT
            and finding_digest(record) == finding
        ):
            decision = Decision(Status.CONSISTENT, reason or "Dismissed after review.")
            if mark(run, [record], decision):
                print(f"Dismissed record {record_id}.")
                return
    print(f"Skipped record {record_id}. The finding is no longer current and eligible.")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=shlex.join(CHECKER),
        description="Check changed artifacts against governing specifications using Depmesh records.",
    )
    parser.add_argument("--mode", choices=list(Mode), type=Mode, help="override consistency.toml for this invocation only")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "frontier",
        help="refresh the cache and list targets with at least one ready record without starting Codex",
        description="Refresh the selected Depmesh cache and list targets with at least one ready record. "
        "This preview starts no Codex jobs and does not change remembered strict targets.",
    )
    cycle = commands.add_parser(
        "run-cycle",
        help="start live Codex checks (20 concurrent jobs by default, exit 10 on a finding or 20 to repeat)",
        description="Run live Codex checks on ready records. Launch jobs during the configured window, "
        "then wait for active jobs. Exit 0 when clear, 10 on a finding or 20 to repeat the cycle.",
    )
    cycle.add_argument("--agent-jobs", "--jobs", type=int, help="override the configured concurrency (default 20)")
    enqueue = commands.add_parser(
        "enqueue",
        help="persist targets for strict runs (use --mode strict)",
        description="Remember targets for later strict runs. Use --mode strict again on subsequent invocations "
        "if consistency.toml selects incremental mode.",
    )
    enqueue.add_argument("files", metavar="PATH", nargs="+", help="project path or @/ artifact ID")
    resolve = commands.add_parser(
        "dismiss",
        help="rescan and dismiss the entire reported record using the printed command",
        description="Use the command printed with the finding. Dismissal marks the entire record consistent, "
        "including every claim in its report. Changed or ineligible findings are skipped.",
    )
    resolve.add_argument("--record", type=int, required=True, help="numeric Depmesh record ID")
    resolve.add_argument("--cache-dir", type=Path, required=True, help="cache directory reported for the finding")
    resolve.add_argument("--finding", required=True, help="digest of the reported endpoints and report")
    resolve.add_argument("--reason", default="", help="replace the report with a reason for dismissal")
    commands.add_parser("self-check", help="test the coordinator with isolated records and simulated agents")
    return parser.parse_args(argv)


def execute(argv: list[str]) -> ExitCode:
    args = parse_args(argv)
    if args.command == "self-check":
        return self_check()
    config = load_config(args.mode)
    if args.command == "enqueue" and config.mode != Mode.STRICT:
        raise CheckerFailure("Use --mode strict enqueue PATH... to track targets outside the branch changes")
    jobs = config.agent_jobs
    if args.command == "run-cycle" and args.agent_jobs is not None:
        jobs = positive_integer(args.agent_jobs, "--agent-jobs")

    run = Run(config, comparison_base(config))
    print(f"mode: {config.mode}")
    print(f"comparison base: {run.merge_base}")
    print(f"check: {run.check}")
    print(f"cache directory: {run.cache_dir}")
    if args.command == "dismiss":
        positive_integer(args.record, "--record")
        if args.cache_dir != run.cache_dir:
            print("Skipped dismissal. The original cache no longer matches the active mode and comparison base.")
            return ExitCode.SUCCESS

    records = scan_records(run)
    if args.command == "enqueue":
        select_targets(run, records, remember=True, extra=tuple(args.files))
        for filename in args.files:
            print(f"Tracking {artifact(filename)} in strict mode.")
        return ExitCode.SUCCESS

    targets = select_targets(run, records, remember=args.command == "run-cycle")
    ready = frontier(run, records, targets)
    if args.command == "dismiss":
        dismiss(run, ready, args.record, args.finding, args.reason)
        return ExitCode.SUCCESS

    files = sorted({record.target for record in ready})
    print(f"selected targets: {len(targets)}")
    print(f"frontier files: {len(files)}")
    print(f"frontier records: {len(ready)}")
    if args.command == "frontier":
        for path in files:
            print(f"- {path}")
        return ExitCode.SUCCESS
    return process_frontier(run, ready, jobs)


def self_check() -> ExitCode:
    """Exercise the real CLI in a disposable cache. Never start the configured agents."""
    from collections import Counter
    from contextlib import redirect_stdout
    from dataclasses import asdict
    from io import StringIO
    from unittest import TestCase, TestLoader, TextTestRunner, mock

    def simulated(agent: Agent, key: str, verdict: str, report: str) -> Agent:
        cmd = (
            sys.executable,
            "-c",
            "import json, sys; from pathlib import Path; "
            "schema, output, key, status, report = sys.argv[1:]; "
            "assert key in json.loads(Path(schema).read_text())['required']; "
            "assert 'Governing specification' in sys.stdin.read(); "
            "Path(output).write_text(json.dumps(dict([(key, status), ('report', report)])))",
            "{schema_path}", "{output_path}", key, verdict, report,
        )
        return replace(agent, cmd=cmd, timeout_seconds=10)

    module = sys.modules[__name__]
    session = PROJECT_ROOT / ".session"
    session.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=session, prefix="consistency-self-check-") as directory:
        root = Path(directory).relative_to(PROJECT_ROOT)
        strict = load_config(Mode.STRICT)
        config = replace(
            strict,
            runtime_dir=root,
            validator=simulated(strict.validator, "check_status", "inconsistent", "## Candidate"),
            reviewer=simulated(strict.reviewer, "review_status", "confirmed", "## Confirmed"),
        )
        run = Run(config, comparison_base(config))
        sample = Record(7, "@/a", "@/b", Status.PENDING, "governs", "rule", "check", None)

        def projection(record: Record) -> ScannedRecord:
            return ScannedRecord(record.record_id, record.source, record.target, record.status)

        scanned = projection(sample)

        def record_cell(record: ScannedRecord, *, check: str = run.check) -> dict[str, Any]:
            return dict(asdict(record), check=check, source_state="present", target_state="present")

        class CoordinatorTests(TestCase):
            def test_modes_and_prompts(self) -> None:
                other = replace(run, merge_base="different")
                self.assertEqual(run.cache_dir, other.cache_dir)
                incremental = replace(load_config(Mode.INCREMENTAL), runtime_dir=root)
                branch = Run(incremental, run.merge_base)
                self.assertNotEqual(branch.cache_dir, replace(branch, merge_base="different").cache_dir)
                self.assertNotEqual(branch.cache_dir, run.cache_dir)
                target = replace(sample, target="@/path with spaces")
                prompt = prompt_for(branch, target, incremental.validator, None)
                for text in (branch.check, branch.merge_base, sample.source, target.target, "-- 'path with spaces'"):
                    self.assertIn(text, prompt)
                self.assertNotIn(run.merge_base, prompt_for(run, sample, config.validator, None))
                with self.assertRaises(CheckerFailure):
                    parse_response('{"check_status":"pending","report":""}', reviewer=False)
                with self.assertRaises(CheckerFailure):
                    parse_response('{"review_status":"confirmed","report":""}', reviewer=True)

            def test_incomplete_assessments(self) -> None:
                for key, reviewer in (("check_status", False), ("review_status", True)):
                    response = json.dumps({key: "failed", "report": "Missing dependency"})
                    with self.assertRaisesRegex(CheckerFailure, "Agent could not complete.*Missing dependency"):
                        parse_response(response, reviewer=reviewer)
                with self.assertRaises(CheckerFailure):
                    parse_response('{"check_status":"consistent","report":"Unable to read"}', reviewer=False)
                plain = parse_response('{"check_status":"consistent","report":""}', reviewer=False)
                self.assertEqual(plain, Decision(Status.CONSISTENT, ""))

            def test_scan_counts_missing_endpoints_before_excluding_them(self) -> None:
                cells = [
                    record_cell(scanned),
                    dict(record_cell(replace(scanned, record_id=8, source="@/gone")), source_state="missing"),
                    dict(record_cell(replace(scanned, record_id=9, target="@/gone")), target_state="missing"),
                ]
                with mock.patch.object(module, "checks", side_effect=[[{"pairs": 3}], cells]):
                    self.assertEqual(scan_records(run), [scanned])

            def test_scan_rejects_mismatched_count(self) -> None:
                with mock.patch.object(module, "checks", side_effect=[[{"pairs": 1}], []]):
                    with self.assertRaisesRegex(CheckerFailure, "scan and query disagree"):
                        scan_records(run)

            def test_scan_rejects_duplicate_ids(self) -> None:
                cells = [record_cell(scanned), record_cell(scanned)]
                with mock.patch.object(module, "checks", side_effect=[[{"pairs": 2}], cells]):
                    with self.assertRaisesRegex(CheckerFailure, "duplicate record ID"):
                        scan_records(run)

            def test_record_filter(self) -> None:
                records = [sample, replace(sample, record_id=8)]
                self.assertEqual(record_filter(records), ["--record", "7", "--record", "8"])
                with self.assertRaises(CheckerFailure):
                    record_filter([])

            def test_frontier(self) -> None:
                project = root / "frontier"
                project.mkdir()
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
[relations.governs]
reverse_id = "governed_by"
rules = ["a => b", "b => bridge", "bridge => c", "x => c", "outside => x", "missing => a"]
[checks.strict_consistency]
relation = "governs"
statuses = ["inconsistent", "pending", "consistent"]
""",
                    encoding="utf-8",
                )
                for name in ("a", "b", "c", "x", "bridge", "outside"):
                    (project / name).touch()
                with (
                    mock.patch.object(module, "DEPMESH", (*DEPMESH, "--config", str(path))),
                    mock.patch.object(module, "command", wraps=command) as invoke,
                ):
                    records = scan_records(run)
                    ready = frontier(run, records, {"@/a", "@/b", "@/c"})

                selection, details = [call.args for call in invoke.call_args_list if "query" in call.args]
                self.assertCountEqual(
                    selection[selection.index("--fields") + 1].split(","),
                    ["check", "record_id", "source", "source_state", "target", "target_state", "status"],
                )
                self.assertIn("--frontier", details)
                self.assertNotIn("--fields", details)
                # The missing predecessor must not block a -> b. The unselected bridge still carries precedence.
                self.assertEqual([(r.source, r.target) for r in ready], [("@/a", "@/b"), ("@/x", "@/c")])

            def test_empty_target_selection_never_queries_the_whole_check(self) -> None:
                with mock.patch.object(module, "checks") as query:
                    self.assertEqual(frontier(run, [scanned], set()), [])
                    query.assert_not_called()

            def test_frontier_rejects_a_record_outside_the_scanned_selection(self) -> None:
                for replacement in (
                    replace(sample, record_id=8),
                    replace(sample, source="@/other"),
                    replace(sample, target="@/other"),
                    replace(sample, status=Status.INCONSISTENT),
                ):
                    with (
                        self.subTest(record=replacement),
                        mock.patch.object(module, "checks", return_value=[record_cell(replacement)]),
                    ):
                        with self.assertRaisesRegex(CheckerFailure, "outside the scanned selection"):
                            frontier(run, [scanned], {scanned.target})

            def test_selection(self) -> None:
                local = replace(run, config=replace(config, runtime_dir=root / "selection"))
                other = replace(scanned, record_id=8, target="@/other")
                records = [scanned, other]
                with mock.patch.object(module, "changed_targets", return_value={scanned.target}) as changed:
                    self.assertEqual(select_targets(local, records, remember=False), {scanned.target})
                    changed.return_value = set()
                    self.assertEqual(select_targets(local, records, remember=False), set())
                    select_targets(local, records, remember=True, extra=("other",))
                    self.assertEqual(select_targets(local, records, remember=False), {other.target})
                    changed.return_value = {scanned.target}
                    select_targets(local, records, remember=True)
                    changed.return_value = set()
                    self.assertEqual(select_targets(local, [scanned], remember=False), {scanned.target})
                    self.assertEqual(select_targets(local, records, remember=False), {scanned.target, other.target})
                    self.assertEqual(select_targets(local, [scanned], remember=True), {scanned.target})
                    self.assertEqual(select_targets(local, records, remember=False), {scanned.target})

            def test_stale_dismissals(self) -> None:
                branch = Run(replace(config, mode=Mode.INCREMENTAL), run.merge_base)
                finding = replace(sample, status=Status.INCONSISTENT, report="## Original")
                args = [
                    "--mode", "incremental", "dismiss", "--record", str(finding.record_id),
                    "--finding", finding_digest(finding), "--cache-dir",
                ]
                with (
                    mock.patch.object(module, "load_config", return_value=branch.config),
                    mock.patch.object(module, "comparison_base", return_value=branch.merge_base),
                    mock.patch.object(module, "changed_targets", return_value={sample.target, "@/different"}) as changed,
                    mock.patch.object(module, "checks") as query,
                    mock.patch.object(module, "mark") as update,
                    redirect_stdout(StringIO()),
                ):
                    old_cache = replace(branch, merge_base="prior").cache_dir
                    self.assertEqual(execute([*args, str(old_cache)]), ExitCode.SUCCESS)
                    query.assert_not_called()
                    for replacement in (
                        replace(finding, record_id=8),
                        sample,
                        replace(finding, report="## Updated"),
                        replace(finding, source="@/different"),
                        replace(finding, target="@/different"),
                    ):
                        query.side_effect = [
                            [{"pairs": 1}],
                            [record_cell(projection(replacement), check=branch.check)],
                            [record_cell(replacement, check=branch.check)],
                        ]
                        self.assertEqual(execute([*args, str(branch.cache_dir)]), ExitCode.SUCCESS)
                    query.side_effect = [[{"pairs": 1}], [record_cell(projection(finding), check=branch.check)]]
                    changed.return_value = set()
                    self.assertEqual(execute([*args, str(branch.cache_dir)]), ExitCode.SUCCESS)
                    update.assert_not_called()

            def test_stale_and_batched_results(self) -> None:
                second = replace(sample, record_id=8, source="@/other")
                stale = replace(sample, record_id=9)
                decision = Decision(Status.CONSISTENT, "")
                with (
                    mock.patch.object(module, "scan_records", return_value=[scanned, projection(second)]),
                    mock.patch.object(module, "select_targets", return_value={sample.target}),
                    mock.patch.object(module, "frontier", return_value=[sample, second]),
                    mock.patch.object(module, "mark", return_value=True) as update,
                ):
                    self.assertFalse(record_decisions(run, {sample: decision, stale: decision, second: decision}))
                    update.assert_called_once_with(run, [sample, second], decision)

            def test_changed_check_description_prevents_marking_same_id(self) -> None:
                updated = replace(sample, check_description="New assessment")
                with (
                    mock.patch.object(module, "scan_records", return_value=[scanned]),
                    mock.patch.object(module, "select_targets", return_value={scanned.target}),
                    mock.patch.object(module, "checks", return_value=[record_cell(updated)]),
                    mock.patch.object(module, "mark") as update,
                ):
                    self.assertFalse(record_decisions(run, {sample: Decision(Status.CONSISTENT, "")}))
                    update.assert_not_called()

            def test_upstream_change(self) -> None:
                upstream = replace(sample, record_id=8, source="@/rule", target=sample.source)
                with (
                    mock.patch.object(module, "assess", return_value=Decision(Status.CONSISTENT, "")),
                    mock.patch.object(module, "scan_records", return_value=[scanned, projection(upstream)]),
                    mock.patch.object(module, "select_targets", return_value={sample.source, sample.target}),
                    mock.patch.object(module, "frontier", return_value=[upstream]) as refresh,
                    mock.patch.object(module, "mark") as update,
                    redirect_stdout(StringIO()),
                ):
                    self.assertEqual(process_frontier(run, [sample], 1), ExitCode.CONTINUE_CYCLE)
                    refresh.assert_called_once_with(run, [scanned, projection(upstream)], {sample.source, sample.target})
                    update.assert_not_called()

            def test_launch_window(self) -> None:
                queue = [sample, replace(sample, record_id=8), replace(sample, record_id=9)]
                with (
                    mock.patch.object(module, "time") as clock,
                    mock.patch.object(module, "assess", return_value=Decision(Status.CONSISTENT, "")) as agent,
                    mock.patch.object(module, "record_decisions", return_value=True) as submit,
                    redirect_stdout(StringIO()),
                ):
                    # Permit one refill, then close the window before a third job can start.
                    clock.monotonic.side_effect = [0, 0, 0.5, config.launch_window_seconds]
                    self.assertEqual(process_frontier(run, queue, 1), ExitCode.CONTINUE_CYCLE)
                    self.assertEqual(agent.call_count, 2)
                    self.assertEqual(submit.call_count, 2)

            def test_cycle_stops(self) -> None:
                queue = [sample, replace(sample, record_id=8)]
                with mock.patch.object(module, "assess", return_value=None) as agent, redirect_stdout(StringIO()):
                    self.assertEqual(process_frontier(run, queue, 1), ExitCode.CONTINUE_CYCLE)
                    agent.assert_called_once()
                    agent.side_effect = CheckerFailure("simulated failure")
                    with self.assertRaises(CheckerFailure):
                        process_frontier(run, queue, 1)
                    self.assertEqual(agent.call_count, 2)

            def test_cli_cycle(self) -> None:
                # Use one real pair, independent of which targets changed on this branch.
                records = scan_records(run)
                counts = Counter(item.target for item in records)
                target = next(item.target for item in records if counts[item.target] == 1)
                pair, = frontier(run, records, {target})
                rejected = simulated(config.reviewer, "review_status", "rejected", "## Rejected")
                check = replace(run, config=replace(config, reviewer=rejected))
                result = assess(check, pair, Event())
                self.assertEqual(result.status, Status.CONSISTENT)
                self.assertIn("## Rejected", result.report)

                def invoke(*args: str) -> tuple[ExitCode, str]:
                    output = StringIO()
                    with redirect_stdout(output):
                        code = execute(list(args))
                    return code, output.getvalue()

                with (
                    mock.patch.object(module, "load_config", return_value=config),
                    mock.patch.object(module, "changed_targets", return_value=set()),
                ):
                    self.assertEqual(invoke("--mode", "strict", "enqueue", pair.target)[0], ExitCode.SUCCESS)
                    code, text = invoke("--mode", "strict", "run-cycle", "--jobs", "1")
                    self.assertEqual(code, ExitCode.INCONSISTENCY_FOUND)
                    self.assertIn(f"record ID: {pair.record_id}", text)
                    self.assertIn("## Candidate", text)
                    self.assertIn("## Confirmed", text)
                    with mock.patch.object(module, "assess", side_effect=AssertionError("unexpected worker")):
                        self.assertEqual(invoke("--mode", "strict", "run-cycle"), (code, text))
                        prefix = "dismiss command: "
                        command_line = next(line[len(prefix):] for line in text.splitlines() if line.startswith(prefix))
                        command_args = shlex.split(command_line)
                        self.assertEqual(command_args[:len(CHECKER)], list(CHECKER))
                        args = command_args[len(CHECKER):]
                        self.assertEqual(invoke(*args, "--reason", "Reviewed")[0], ExitCode.SUCCESS)
                        self.assertEqual(invoke("--mode", "strict", "run-cycle")[0], ExitCode.SUCCESS)
                cell, = checks(run, "query", "--record", str(pair.record_id))
                self.assertEqual((cell["status"], cell["report"]), ("consistent", "Reviewed"))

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
