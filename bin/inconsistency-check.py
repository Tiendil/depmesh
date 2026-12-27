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
import time
import tomllib
from collections import defaultdict
from collections.abc import Iterable, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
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


class AgentVerdict(StrEnum):
    CONSISTENT = "consistent"
    INCONSISTENT = "inconsistent"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    FAILED = "failed"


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
class Agent:
    cmd: tuple[str, ...]
    timeout_seconds: int
    prompt: str
    schema: dict[str, Any]


# TODO Remove the coordinator's agent settings and runner once the incremental processors
# can assess changes against the exact Git comparison base selected for the cycle.
@dataclass(frozen=True, slots=True)
class IncrementalConfig:
    comparison_base_refs: tuple[str, ...]
    validator: Agent
    reviewer: Agent
    criteria: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Config:
    runtime_dir: Path
    agent_jobs: int
    launch_window_seconds: int
    incremental: IncrementalConfig | None

    @property
    def mode(self) -> Mode:
        return Mode.INCREMENTAL if self.incremental is not None else Mode.STRICT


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

    @property
    def unresolved_statuses(self) -> tuple[Status, ...]:
        if self.config.mode == Mode.STRICT:
            return Status.PENDING, Status.SUSPECTED, Status.INCONSISTENT
        return Status.PENDING, Status.INCONSISTENT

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
    relation_description: str
    check_description: str
    report: str | None

    @property
    def missing(self) -> bool:
        return FileState.MISSING in (self.source_state, self.target_state)


@dataclass(frozen=True, slots=True)
class Decision:
    status: Status
    report: str


MISSING_INPUT = Decision(Status.SKIPPED, "The source or target was missing at scan time.")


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


def load_agent(settings: dict[str, Any], *, reviewer: bool) -> Agent:
    status_key = "review_status" if reviewer else "check_status"
    prompt = settings["prompt"]["template"]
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


def load_incremental(settings: dict[str, Any]) -> IncrementalConfig:
    return IncrementalConfig(
        comparison_base_refs=string_list(settings["comparison_base_refs"], "comparison_base_refs"),
        validator=load_agent(settings["agent_validator"], reviewer=False),
        reviewer=load_agent(settings["agent_reviewer"], reviewer=True),
        criteria=string_list(settings["criteria"]["common"], "criteria.common"),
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
        return Config(
            runtime_dir=directory,
            agent_jobs=positive_integer(settings["agent_jobs"], "agent_jobs"),
            launch_window_seconds=positive_integer(settings["launch_window_seconds"], "launch_window_seconds"),
            incremental=load_incremental(settings) if mode == Mode.INCREMENTAL else None,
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


def comparison_base(config: IncrementalConfig) -> str:
    for ref in config.comparison_base_refs:
        if subprocess.run(  # noqa: S603
            ["git", "rev-parse", "--verify", "--quiet", ref], cwd=PROJECT_ROOT, stdout=subprocess.DEVNULL
        ).returncode == 0:
            return command("git", "merge-base", ref, "HEAD").strip()
    raise CheckerFailure(f"No comparison base exists among {', '.join(config.comparison_base_refs)}")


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


def mark(run: Run, records: list[Record], decision: Decision) -> bool:
    args = record_filter(records)
    if decision.report:
        args.extend(("--report", "-"))
    cell = checks(
        run, "mark", decision.status, "--if-current", "--status", records[0].status, *args, stdin=decision.report or None
    )[0]
    count = cell.get("records_changed")
    if type(count) is not int or not 0 <= count <= len(records):
        raise CheckerFailure(f"Invalid checks mark acknowledgement: {cell!r}")
    return count == len(records)


def query_targets(run: Run, targets: set[str], *args: str) -> list[dict[str, Any]]:
    """Supply literal target paths, including an empty selection, without expanding the argument list."""
    for path in targets:
        if "\n" in path or "\r" in path:
            raise CheckerFailure(f"Cannot pass a target with a line break to --files-from: {path!r}")
    cells = checks(run, "query", "--files-from", "-", "--match", "target", *args, stdin="\n".join(sorted(targets)))
    for cell in cells:
        if not isinstance(cell.get("target"), str) or cell["target"] not in targets:
            raise CheckerFailure(f"Unexpected target in query result: {cell!r}")
    return cells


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
            if status not in run.unresolved_statuses:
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
                    relation_description=cell["relation_description"] or "",
                    check_description=cell["check_description"] or "",
                    report=cell["report"],
                )
            )
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise CheckerFailure(f"Invalid Depmesh check record: {cell!r}") from error
    return records


def frontier(run: Run, targets: set[str] | None) -> list[Record]:
    """Ask Depmesh which unresolved records can run first."""
    args = ["--frontier"]
    for status in run.unresolved_statuses:
        args.extend(("--status", status))
    cells = checks(run, "query", *args) if targets is None else query_targets(run, targets, *args)
    return unresolved_records(run, cells)


def prompt_for(run: Run, record: Record, agent: Agent, candidate: str | None) -> str:
    assert run.merge_base is not None and run.config.incremental is not None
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
        criteria="\n".join(f"- {item}" for item in run.config.incremental.criteria),
        validator_report=f"Validator candidate\n{fence}\n{candidate}\n{fence}" if candidate is not None else "",
        merge_base=run.merge_base,
        diff_command=f'GIT_EXTERNAL_DIFF="difft --display=inline --color=never --context=6" {diff}',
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
    assert run.config.incremental is not None
    reviewer = candidate is not None
    agent = run.config.incremental.reviewer if reviewer else run.config.incremental.validator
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


def assess(run: Run, record: Record, cancelled: Event) -> Decision | None:
    if record.missing:
        return MISSING_INPUT
    if not inputs_available([record]):
        return None

    try:
        validation = run_agent(run, record, cancelled)
        if validation.status == Status.CONSISTENT:
            return validation
        review = run_agent(run, record, cancelled, validation.report)
    except CheckerFailure:
        # Either agent can lose an input after the initial read. Only a confirmed absence warrants a rescan.
        if input_disappeared(record):
            return None
        raise

    outcome = AgentVerdict.CONFIRMED if review.status == Status.INCONSISTENT else AgentVerdict.REJECTED
    return Decision(
        review.status,
        f"## Reviewer {outcome} the validator candidate\n\n{review.report.strip()}"
        f"\n\n## Validator candidate report\n\n{validation.report.strip()}",
    )


def record_decisions(run: Run, decisions: dict[Record, Decision]) -> bool:
    """Rescan before marking. Only unchanged, still-pending record IDs may receive results."""
    if run.config.incremental is not None and comparison_base(run.config.incremental) != run.merge_base:
        return False

    # Agents read live files. After an input changes we cannot tell which version they assessed.
    # A new prerequisite can block presentation without changing the assessed inputs.
    scan_records(run)

    # All records for this check share the same prompt metadata. It can change without changing record IDs.
    cells = checks(run, "query", "--status", Status.PENDING, "--limit", "1")
    if not cells:
        return False
    current, = unresolved_records(run, cells)
    batches: dict[Decision, list[Record]] = defaultdict(list)
    for record, decision in decisions.items():
        if (
            record.relation != current.relation
            or record.relation_description != current.relation_description
            or record.check_description != current.check_description
        ):
            return False
        batches[decision].append(record)

    # Depmesh skips stale IDs in each batch. Save the other decisions even if one batch falls short.
    fresh = True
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


def process_strict(run: Run, ready: list[Record], jobs: int) -> ExitCode:
    missing: dict[Status, list[Record]] = defaultdict(list)
    for record in ready:
        if record.missing:
            missing[record.status].append(record)
    if missing:
        for batch in missing.values():
            mark(run, batch, MISSING_INPUT)
        # A skip may expose another pair with a missing file on the initial processing frontier.
        print("Rescan after skipping missing inputs.")
        return ExitCode.CONTINUE_CYCLE
    if not inputs_available(ready):
        print("An input disappeared. Rescan before continuing.")
        return ExitCode.CONTINUE_CYCLE
    try:
        result = checks(
            run, "process", "--frontier", "--jobs", str(jobs),
            "--launch-window", f"{run.config.launch_window_seconds}s", "--stop-on", Status.INCONSISTENT,
        )[0]
    except CommandFailure as error:
        if not needs_rescan(error.stdout, ready):
            raise
        print("The assessment inputs changed. Rescan before continuing.")
        return ExitCode.CONTINUE_CYCLE

    match ProcessOutcome(result["outcome"]):
        case ProcessOutcome.BLOCKED:
            raise CheckerFailure(f"Strict processing needs manual decisions for records {result['record_ids']}")
        case ProcessOutcome.STOPPED:
            scan_records(run)
            findings = {r.record_id: r for r in frontier(run, None) if r.status == Status.INCONSISTENT}
            for record_id in result["record_ids"]:
                if record_id in findings:
                    return show_finding(run, findings[record_id])
            print("The finding is no longer current and eligible.")
        case ProcessOutcome.LIMITED | ProcessOutcome.COMPLETED:
            print(f"Strict processing {result['outcome']}. Rescan for unresolved work.")
    return ExitCode.CONTINUE_CYCLE


def process_frontier(run: Run, ready: list[Record], jobs: int) -> ExitCode:
    if not ready:
        print("No unresolved records in the selected scope.")
        return ExitCode.SUCCESS
    for record in ready:
        if record.status == Status.INCONSISTENT:
            return show_finding(run, record)
    if run.config.mode == Mode.STRICT:
        return process_strict(run, ready, jobs)

    remaining = iter(ready)
    cancelled = Event()
    stale = False
    found = False
    decisions = {}
    active = {}
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        # Leave time in Donna's action for the last validator and reviewer to finish.
        deadline = time.monotonic() + run.config.launch_window_seconds
        try:
            while True:
                while not (stale or found) and len(active) < jobs and time.monotonic() < deadline:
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
                            found = True

                if decisions and (not active or (not found and len(decisions) >= jobs)):
                    if not record_decisions(run, decisions):
                        stale = True
                    decisions.clear()
        finally:
            cancelled.set()

    if stale:
        print("The assessment inputs changed. Rescan before continuing.")
        return ExitCode.CONTINUE_CYCLE
    if found:
        refreshed = frontier(run, run.current_targets())
        findings = {record.record_id: record for record in refreshed if record.status == Status.INCONSISTENT}
        for record in ready:
            if record.record_id in findings:
                return show_finding(run, findings[record.record_id])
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
        description="Skip pairs with missing files. Run Codex on ready pairs and resume saved strict reviews. "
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

    run = Run(config, comparison_base(config.incremental) if config.incremental is not None else None)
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
    return process_frontier(run, ready, jobs)


def self_check() -> ExitCode:
    """Exercise the real CLI in a disposable cache. Never start the configured agents."""
    import os
    from contextlib import redirect_stdout
    from dataclasses import asdict, replace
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
        config = replace(load_config(Mode.STRICT), runtime_dir=root)
        run = Run(config, None)
        incremental = load_config(Mode.INCREMENTAL)
        agents = incremental.incremental
        assert agents is not None
        simulated_agents = replace(
            agents,
            validator=simulated(agents.validator, "check_status", "inconsistent", "## Candidate"),
            reviewer=simulated(agents.reviewer, "review_status", "confirmed", "## Confirmed"),
        )
        branch = Run(replace(incremental, runtime_dir=root, incremental=simulated_agents), "test-base")
        sample = Record(
            7, "@/a", "@/b", Status.PENDING, FileState.PRESENT, FileState.PRESENT, "governs", "rule", "check", None
        )

        def record_cell(record: Record) -> dict[str, Any]:
            return dict(asdict(record), check=branch.check)

        class CoordinatorTests(TestCase):
            def test_modes_and_prompts(self) -> None:
                self.assertIsNone(config.incremental)
                self.assertEqual(run.cache_dir, root / "depmesh")
                self.assertEqual(branch.cache_dir, run.cache_dir)
                self.assertEqual(run.context, "strict")
                self.assertEqual(branch.context, "incremental:test-base")
                self.assertEqual(replace(branch, merge_base="different").context, "incremental:different")
                target = replace(sample, target="@/path with spaces")
                prompt = prompt_for(branch, target, agents.validator, None)
                for text in (branch.check, branch.merge_base, sample.source, target.target, "-- 'path with spaces'"):
                    self.assertIn(text, prompt)
                review = prompt_for(branch, target, agents.reviewer, "## Candidate")
                self.assertIn(branch.merge_base, review)
                self.assertIn("## Candidate", review)
                with self.assertRaises(CheckerFailure):
                    parse_response('{"check_status":"pending","report":""}', reviewer=False)
                with self.assertRaises(CheckerFailure):
                    parse_response('{"review_status":"confirmed","report":""}', reviewer=True)

            def test_incremental_reviewer_confirms_or_rejects_the_candidate(self) -> None:
                record = replace(sample, source=f"@/{root}/rule.md", target=f"@/{root}/app.py")
                (root / "rule.md").touch()
                (root / "app.py").touch()
                for verdict, status in (("confirmed", Status.INCONSISTENT), ("rejected", Status.CONSISTENT)):
                    with self.subTest(verdict=verdict):
                        reviewer = simulated(agents.reviewer, "review_status", verdict, f"## {verdict}")
                        settings = replace(simulated_agents, reviewer=reviewer)
                        local = replace(branch, config=replace(branch.config, incremental=settings))
                        result = assess(local, record, Event())
                        self.assertEqual(result.status, status)
                        self.assertIn("## Candidate", result.report)
                        self.assertIn(f"## {verdict}", result.report)

            def test_incomplete_assessments(self) -> None:
                for key, reviewer in (("check_status", False), ("review_status", True)):
                    response = json.dumps({key: "failed", "report": "Missing dependency"})
                    with self.assertRaisesRegex(CheckerFailure, "Agent could not complete.*Missing dependency"):
                        parse_response(response, reviewer=reviewer)
                with self.assertRaises(CheckerFailure):
                    parse_response('{"check_status":"consistent","report":"Unable to read"}', reviewer=False)
                plain = parse_response('{"check_status":"consistent","report":""}', reviewer=False)
                self.assertEqual(plain, Decision(Status.CONSISTENT, ""))

            def test_file_disappearing_after_scan_needs_a_rescan(self) -> None:
                record = replace(sample, source=f"@/{root}/disappeared")
                with mock.patch.object(module, "run_agent") as agent:
                    self.assertIsNone(assess(branch, record, Event()))
                    agent.assert_not_called()

            def test_agent_failure_needs_a_rescan_only_if_an_input_disappeared(self) -> None:
                source, target = root / "source", root / "target"
                record = replace(sample, source=f"@/{source}", target=f"@/{target}")
                source.touch()
                target.touch()
                with mock.patch.object(module, "run_agent", side_effect=CheckerFailure("agent failed")):
                    with self.assertRaisesRegex(CheckerFailure, "agent failed"):
                        assess(branch, record, Event())

                def lose_input(
                    _run: Run, _record: Record, _cancelled: Event, candidate: str | None = None
                ) -> Decision:
                    if reviewer and candidate is None:
                        return Decision(Status.INCONSISTENT, "## Candidate")
                    path.rename(path.with_suffix(".gone"))
                    raise CheckerFailure("agent failed")

                for reviewer, path in ((False, source), (True, target)):
                    with (
                        self.subTest(reviewer=reviewer),
                        mock.patch.object(module, "run_agent", side_effect=lose_input),
                    ):
                        self.assertIsNone(assess(branch, record, Event()))
                        path.with_suffix(".gone").rename(path)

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
                    mock.patch.object(module, "run_agent", side_effect=AssertionError("unexpected worker")),
                    redirect_stdout(StringIO()) as output,
                ):
                    with mock.patch.object(module, "command", wraps=command) as invoke:
                        self.assertEqual(execute(["frontier"]), ExitCode.SUCCESS)
                    files = [line for line in output.getvalue().splitlines() if line.startswith("- ")]
                    self.assertEqual(files, ["- @/a", "- @/absent"])
                    self.assertIn(f"context: {local.context}", output.getvalue())
                    changed.assert_called_once_with(local.merge_base)
                    self.assertFalse(any("mark" in call.args for call in invoke.call_args_list))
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
                    [dict(cell, status="suspected")],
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

            def test_short_batch_requests_a_rescan_and_preserves_later_decisions(self) -> None:
                stale = replace(sample, record_id=8, source="@/other")
                missing = replace(sample, record_id=9, source_state=FileState.MISSING)
                decision = Decision(Status.CONSISTENT, "")
                skipped = Decision(Status.SKIPPED, "Missing source")
                with (
                    mock.patch.object(module, "comparison_base", return_value=branch.merge_base),
                    mock.patch.object(module, "scan_records"),
                    mock.patch.object(module, "checks") as invoke,
                ):
                    invoke.side_effect = [[record_cell(sample)], [{"records_changed": 1}], [{"records_changed": 1}]]
                    self.assertFalse(record_decisions(branch, {sample: decision, stale: decision, missing: skipped}))
                self.assertEqual(invoke.call_args_list, [
                    mock.call(branch, "query", "--status", Status.PENDING, "--limit", "1"),
                    mock.call(
                        branch, "mark", Status.CONSISTENT, "--if-current", "--status", Status.PENDING,
                        "--record", "7", "--record", "8", stdin=None,
                    ),
                    mock.call(
                        branch, "mark", Status.SKIPPED, "--if-current", "--status", Status.PENDING,
                        "--record", "9", "--report", "-", stdin=skipped.report,
                    ),
                ])

            def test_changed_merge_base_prevents_incremental_marking(self) -> None:
                with (
                    mock.patch.object(module, "comparison_base", return_value="changed"),
                    mock.patch.object(module, "checks") as invoke,
                ):
                    self.assertFalse(record_decisions(branch, {sample: Decision(Status.CONSISTENT, "")}))
                    invoke.assert_not_called()

            def test_absent_or_changed_prompt_metadata_prevents_marking(self) -> None:
                for cells in (
                    [],
                    [record_cell(replace(sample, check_description="New assessment"))],
                    [record_cell(replace(sample, relation="different"))],
                    [record_cell(replace(sample, relation_description="New rule"))],
                ):
                    with (
                        self.subTest(cells=cells),
                        mock.patch.object(module, "comparison_base", return_value=branch.merge_base),
                        mock.patch.object(module, "scan_records"),
                        mock.patch.object(module, "checks", return_value=cells),
                        mock.patch.object(module, "mark") as update,
                    ):
                        self.assertFalse(record_decisions(branch, {sample: Decision(Status.CONSISTENT, "")}))
                        update.assert_not_called()

            def test_new_upstream_record_blocks_presentation_but_preserves_the_result(self) -> None:
                upstream = replace(sample, record_id=8, source="@/rule", target=sample.source)
                finding = Decision(Status.INCONSISTENT, "## Finding")
                with (
                    mock.patch.object(module, "comparison_base", return_value=branch.merge_base),
                    mock.patch.object(module, "changed_targets", return_value={sample.target}),
                    mock.patch.object(module, "assess", return_value=finding),
                    mock.patch.object(module, "scan_records"),
                    mock.patch.object(module, "checks", return_value=[record_cell(sample)]),
                    mock.patch.object(module, "frontier", return_value=[upstream]) as refresh,
                    mock.patch.object(module, "mark", return_value=True) as update,
                    redirect_stdout(StringIO()),
                ):
                    self.assertEqual(process_frontier(branch, [sample], 1), ExitCode.CONTINUE_CYCLE)
                    update.assert_called_once_with(branch, [sample], finding)
                    refresh.assert_called_once_with(branch, {sample.target})

            def test_reports_the_first_still_ready_finding_with_its_current_report(self) -> None:
                second = replace(sample, record_id=8, source="@/other")
                first_finding = replace(sample, status=Status.INCONSISTENT, report="## Updated report")
                second_finding = replace(second, status=Status.INCONSISTENT, report="## Other")
                with (
                    mock.patch.object(module, "changed_targets", return_value={sample.target}),
                    mock.patch.object(module, "assess", return_value=Decision(Status.INCONSISTENT, "## Original")),
                    mock.patch.object(module, "record_decisions", return_value=True),
                    mock.patch.object(module, "frontier", return_value=[second_finding, first_finding]),
                    redirect_stdout(StringIO()) as output,
                ):
                    self.assertEqual(process_frontier(branch, [sample, second], 2), ExitCode.INCONSISTENCY_FOUND)
                self.assertIn("## Updated report", output.getvalue())
                self.assertNotIn("## Original", output.getvalue())

            def test_launch_window(self) -> None:
                queue = [sample, replace(sample, record_id=8), replace(sample, record_id=9)]
                with (
                    mock.patch.object(module, "time") as clock,
                    mock.patch.object(module, "assess", return_value=Decision(Status.CONSISTENT, "")) as agent,
                    mock.patch.object(module, "record_decisions", return_value=True) as submit,
                    redirect_stdout(StringIO()),
                ):
                    # Permit one refill, then close the window before a third job can start.
                    clock.monotonic.side_effect = [0, 0, 0.5, branch.config.launch_window_seconds]
                    self.assertEqual(process_frontier(branch, queue, 1), ExitCode.CONTINUE_CYCLE)
                    self.assertEqual(agent.call_count, 2)
                    self.assertEqual(submit.call_count, 2)

            def test_cycle_stops(self) -> None:
                queue = [sample, replace(sample, record_id=8)]
                with mock.patch.object(module, "assess", return_value=None) as agent, redirect_stdout(StringIO()):
                    self.assertEqual(process_frontier(branch, queue, 1), ExitCode.CONTINUE_CYCLE)
                    agent.assert_called_once()
                    agent.side_effect = CheckerFailure("simulated failure")
                    with self.assertRaises(CheckerFailure):
                        process_frontier(branch, queue, 1)
                    self.assertEqual(agent.call_count, 2)

            def test_strict_missing_inputs_are_skipped_before_processing(self) -> None:
                pending = replace(sample, source_state=FileState.MISSING)
                review = replace(sample, record_id=8, status=Status.SUSPECTED, target_state=FileState.MISSING)
                ready = [pending, review, replace(sample, record_id=9)]
                with (
                    mock.patch.object(module, "checks", return_value=[{"records_changed": 1}]) as invoke,
                    redirect_stdout(StringIO()),
                ):
                    self.assertEqual(process_frontier(run, ready, 2), ExitCode.CONTINUE_CYCLE)
                self.assertEqual(invoke.call_args_list, [
                    mock.call(
                        run, "mark", Status.SKIPPED, "--if-current", "--status", record.status,
                        "--record", str(record.record_id), "--report", "-", stdin=MISSING_INPUT.report,
                    )
                    for record in (pending, review)
                ])

            def test_strict_preflight_rechecks_text_inputs(self) -> None:
                path = root / "strict-input"
                target = root / "strict-target"
                target.touch()
                record = replace(sample, source=f"@/{path}", target=f"@/{target}")
                with mock.patch.object(module, "checks") as invoke, redirect_stdout(StringIO()):
                    self.assertEqual(process_strict(run, [record], 1), ExitCode.CONTINUE_CYCLE)
                    for contents, reason in ((b"\x00", "binary"), (b"\xff", "non-UTF-8")):
                        path.write_bytes(contents)
                        with self.assertRaisesRegex(CheckerFailure, reason):
                            process_strict(run, [record], 1)
                    invoke.assert_not_called()

            def test_strict_process_outcomes(self) -> None:
                with (
                    mock.patch.object(module, "inputs_available", return_value=True),
                    mock.patch.object(module, "checks") as invoke,
                    redirect_stdout(StringIO()),
                ):
                    for outcome in ("limited", "completed"):
                        invoke.return_value = [{"outcome": outcome, "record_ids": []}]
                        self.assertEqual(process_strict(run, [sample], 3), ExitCode.CONTINUE_CYCLE)
                    invoke.return_value = [{"outcome": "blocked", "record_ids": [7]}]
                    with self.assertRaisesRegex(CheckerFailure, "manual decisions.*7"):
                        process_strict(run, [sample], 3)

            def test_strict_stop_does_not_present_a_finding_after_it_loses_precedence(self) -> None:
                upstream = replace(sample, record_id=8, source="@/rule", target=sample.source)
                with (
                    mock.patch.object(module, "inputs_available", return_value=True),
                    mock.patch.object(module, "checks", return_value=[{"outcome": "stopped", "record_ids": [7]}]),
                    mock.patch.object(module, "scan_records") as scan,
                    mock.patch.object(module, "frontier", return_value=[upstream]),
                    redirect_stdout(StringIO()) as output,
                ):
                    self.assertEqual(process_strict(run, [sample], 1), ExitCode.CONTINUE_CYCLE)
                scan.assert_called_once_with(run)
                self.assertNotIn("dismiss command", output.getvalue())

            def test_strict_retries_only_stale_records_and_failures_with_disappeared_inputs(self) -> None:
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
                            self.assertEqual(process_strict(run, [present, missing], 2), ExitCode.CONTINUE_CYCLE)
                        else:
                            with self.assertRaises(CommandFailure):
                                process_strict(run, [present, missing], 2)

            def test_strict_cycle_without_git(self) -> None:
                project = (root / "strict").resolve()
                project.mkdir()
                executable = project / "codex"
                executable.write_text(
                    f"#!{sys.executable}\n" + r"""
import json
import sys
from pathlib import Path

prompt = sys.stdin.read()
context = json.loads(prompt.splitlines()[-1])
record, = context["records"]
assert context["check"] == "strict_consistency" and context["relation"] == "governs"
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
                # Check the effective PATH inside the working-tree CLI after mise and uv adjust it.
                selector = [
                    sys.executable, "-c",
                    "import shutil, sys\nif shutil.which('codex') != sys.argv[1]: sys.exit('Unsafe Codex path')\n"
                    "print('app.py')", str(executable),
                ]
                source = (PROJECT_ROOT / "depmesh.toml").read_text(encoding="utf-8")
                strict = source[source.index("[checks.strict_consistency]"):]
                processors = tomllib.loads(strict)["checks"]["strict_consistency"]["processors"]
                self.assertEqual(set(processors), {"validate", "review"})
                for processor in processors.values():
                    self.assertEqual(processor["kind"], "codex_cli")
                    for text in ("comparison base", "git ", "difft", "changed hunk", "changed file"):
                        self.assertNotIn(text, processor["prompt"].lower())
                path = project / "depmesh.toml"
                path.write_text(
                    f"""version = 3
[file_selectors]
fixture = {json.dumps(selector)}
[filesets]
rules = "@/rules.md"
app = "@/app.py"
[relations.governs]
reverse_id = "governed_by"
rules = ["rules => app"]
{strict}
[checks.strict_consistency.modes.default]
files = "fixture"
policy = "target"
""",
                    encoding="utf-8",
                )
                (project / "rules.md").touch()
                (project / "app.py").touch()
                self.enterContext(mock.patch.object(module, "DEPMESH", (*DEPMESH, "--config", str(path))))
                self.enterContext(mock.patch.object(module, "PROJECT_ROOT", project))
                self.enterContext(mock.patch.object(module, "load_config", return_value=config))
                self.enterContext(mock.patch.object(module, "comparison_base", side_effect=AssertionError("Git base")))
                self.enterContext(mock.patch.object(module, "changed_targets", side_effect=AssertionError("Git diff")))
                self.enterContext(mock.patch.object(module, "assess", side_effect=AssertionError("legacy worker")))
                calls = project / "calls"

                def invoke(*args: str) -> tuple[ExitCode, str]:
                    output = StringIO()
                    with redirect_stdout(output):
                        code = execute(list(args))
                    return code, output.getvalue()

                with mock.patch.object(module, "command", wraps=command) as commands:
                    code, preview = invoke("--mode", "strict", "frontier")
                self.assertEqual(code, ExitCode.SUCCESS)
                self.assertIn("- @/app.py", preview)
                self.assertIn("context: strict", preview)
                self.assertNotIn("comparison base", preview)
                self.assertFalse(calls.exists())
                query, = [call for call in commands.call_args_list if "query" in call.args]
                self.assertNotIn("--files-from", query.args)
                self.assertNotIn("--match", query.args)
                self.assertIn("--frontier", query.args)
                self.assertIn("pending", query.args)
                self.assertIn("suspected", query.args)
                self.assertIn("inconsistent", query.args)
                with self.assertRaises(CommandFailure) as caught:
                    invoke("--mode", "strict", "run-cycle", "--jobs", "1")
                error = json.loads(caught.exception.stdout)
                self.assertEqual((error["code"], error["processor"]), ("assessment_failed", "review"))
                pair, = frontier(run, None)
                self.assertEqual(
                    (pair.record_id, pair.status, pair.report), (error["record_id"], Status.SUSPECTED, "## Candidate")
                )
                self.assertEqual(calls.read_text().splitlines(), ["pending", "suspected"])

                (project / "retry").touch()
                with mock.patch.object(module, "checks", wraps=checks) as operations:
                    code, text = invoke("--mode", "strict", "run-cycle", "--jobs", "3")
                self.assertEqual(
                    [call.args[1] for call in operations.call_args_list],
                    ["scan", "summary", "query", "process", "scan", "summary", "query"],
                )
                self.assertEqual(operations.call_args_list[3].args, (
                    run, "process", "--frontier", "--jobs", "3", "--launch-window",
                    f"{config.launch_window_seconds}s", "--stop-on", "inconsistent",
                ))
                self.assertEqual(code, ExitCode.INCONSISTENCY_FOUND)
                self.assertIn(f"record ID: {pair.record_id}", text)
                self.assertIn("## Candidate", text)
                self.assertIn("## Confirmed", text)
                self.assertEqual(invoke("--mode", "strict", "run-cycle"), (code, text))
                prefix = "dismiss command: "
                command_line = next(line[len(prefix):] for line in text.splitlines() if line.startswith(prefix))
                command_args = shlex.split(command_line)
                self.assertEqual(command_args[:len(CHECKER)], list(CHECKER))
                args = command_args[len(CHECKER):]
                self.assertEqual(args[args.index("--context") + 1], "strict")
                self.assertEqual(args[args.index("--cache-dir") + 1], str(run.cache_dir))
                self.assertEqual(invoke(*args, "--reason", "Reviewed")[0], ExitCode.SUCCESS)
                self.assertEqual(invoke("--mode", "strict", "run-cycle")[0], ExitCode.SUCCESS)
                self.assertEqual(calls.read_text().splitlines(), ["pending", "suspected", "suspected"])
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
