# Inconsistency Check Workflow

```toml donna
kind = "donna.lib.workflow"
vars.mode.type = "string"
vars.mode.default = "incremental"
vars.mode.description = "Compare tracked targets with local main (incremental) or check every pair (strict)."
vars.jobs.type = "integer"
vars.jobs.default = 20
vars.jobs.description = "Maximum concurrent Codex sessions. Use a positive integer."
vars.output.type = "string"
vars.diagnostics.type = "string"
contract.inputs = ["mode", "jobs"]
```

Check artifacts against their specifications and repeat after each fix or dismissal.
The default incremental mode compares tracked targets in the working tree directly with the local `main` branch, including staged and unstaged edits.
The `incremental` context reuses results for unchanged file pairs even when `main` moves.
The scan also checks deleted paths supplied by Git against the relation rules.
Pass `--var mode=strict` to check every pair independently of Git.
Use `--var jobs=2` to limit concurrency for the run. The default is 20 Codex sessions at once.

## Run Consistency Cycle

```toml donna
id = "cycle"
kind = "donna.lib.run_script"
arguments = ["$mode", "$jobs"]
capture.output = "stdout"
capture.diagnostics = "stderr"
on_success = "done()"
on_exit.10 = "resolve()"
on_exit.20 = "cycle()"
on_failure = "failure()"
timeout = 7800
```

```python donna script
#!/usr/bin/env python3
import json
import shlex
import subprocess
import sys

mode, jobs = sys.argv[1:]
if mode not in ("incremental", "strict"):
    sys.exit("Use mode=incremental or mode=strict.")
if int(jobs) < 1:
    sys.exit("Use a positive number of jobs.")

cache = ".session/inconsistency-check/depmesh"
check = f"{mode}_consistency"
depmesh = ["mise", "run", "depmesh:cli", "--", "--cache-dir", cache]
scope = ["--context", mode, "--check", check]
print(f"check: {check}\ncontext: {mode}\ncache directory: {cache}", flush=True)

result = subprocess.run(
    [*depmesh, "-p", "automation", "checks", "process", *scope, "--scan", "--jobs", jobs, "--launch-window", "5m"],
    stdout=subprocess.PIPE, encoding="utf-8",
)
try:
    cells = [json.loads(line) for line in result.stdout.split("\n") if line]
    messages = [cell for cell in cells if cell["type"] != "warning"]
except (ValueError, KeyError, TypeError):
    print(result.stdout, end="")
    sys.exit("Invalid Depmesh output")

if result.returncode:
    print(result.stdout, end="")
    if messages and all(cell.get("code") == "stale_record" and cell["type"] == "error" for cell in messages):
        sys.exit(20)
    sys.exit(1)

for cell in cells:
    if cell["type"] != "action_request":
        print(json.dumps(cell, ensure_ascii=False))

match messages:
    case [{"type": "check_process", "frontier_size": int(size)}, {"type": "check_summary"}]:
        sys.exit(20 if size else 0)
    case [{"type": "check_process"}, {"type": "check_summary"},
          {"type": "action_request", "action_request_id": request, "content": text, "transitions": statuses}]:
        print("".join(c if c.isprintable() or c == "\n" else ascii(c)[1:-1] for c in text.replace("\r\n", "\n")))
        print("\nDepmesh completion commands for this finding")
        for status in statuses:
            print(shlex.join([*depmesh, "-p", "llm", "complete-action-request", "--no-continue", request, status]))
        sys.exit(10)
    case _:
        sys.exit("Invalid Depmesh processing result")
```

## Resolve a Finding

```toml donna
id = "resolve"
kind = "donna.lib.request_action"
```

{{ donna.lib.task_variable("output") | quote("md_fence", "text") }}
{{ donna.lib.task_variable("diagnostics") | quote("md_fence", "text") }}

Follow the Depmesh request above. Its ID belongs to Depmesh.
Keep `--no-continue` in the completion command so Donna can run the next scan.
After a fix, dismissal or requeue, choose {{ donna.lib.goto("cycle") }} to rescan.
If you cannot resolve the finding, choose {{ donna.lib.goto("blocked") }}.

## Handle Checker Failure

```toml donna
id = "failure"
kind = "donna.lib.request_action"
```

{{ donna.lib.task_variable("output") | quote("md_fence", "text") }}
{{ donna.lib.task_variable("diagnostics") | quote("md_fence", "text") }}

Diagnose the failure under AGENTS.md. Invalid workflow inputs block this run. Report how to correct them.
When an error gives a `record_id`, inspect the saved record before retrying.
Use `mise run depmesh:cli -- -p llm --cache-dir '<cache>' checks query --context '<context>' --check '<check>' --record '<id>'` with the reported values.
Preserve saved reports so review can resume.
Only for a current `suspected` record with a missing or blank report, replace `query` with `mark pending --if-current --status suspected` to repeat validation.
After a repair, choose {{ donna.lib.goto("cycle") }}. If unresolved, choose {{ donna.lib.goto("blocked") }}.

## Finish

```toml donna
id = "done"
kind = "donna.lib.finish"
```

{{ donna.lib.task_variable("output") | quote("md_fence", "text") }}

No unresolved records remain in scope. Report changes, dismissals, verification and remaining risks.

## Blocked

```toml donna
id = "blocked"
kind = "donna.lib.finish"
```

Report the blocker, completed work and what remains unresolved.
