# Polishing Workflow

```toml donna
kind = "donna.lib.workflow"
start_operation_id = "intro"
```

Format Depmesh's Python code, check formatting, module boundaries, code conventions, types, and spelling, and run the tests.

## Introduction

```toml donna
id = "intro"
kind = "donna.lib.output"
fsm_mode = "start"
next_operation_id = "run_autoflake_script"
```

{{ donna.lib.include("@/.harness/workflows/polish/conventions.md") }}

If a reported failure cannot be repaired within the authorized scope, ask the developer and wait for resolution before completing the action request.

## Run Autoflake

```toml donna
id = "run_autoflake_script"
kind = "donna.lib.run_script"
save_stdout_to = "autoflake_output"
goto_on_success = "run_isort_script"
goto_on_failure = "fix_autoflake"
```

```bash donna script
#!/usr/bin/env bash

mise run format:depmesh:autoflake 2>&1
```

## Fix Autoflake Issues

```toml donna
id = "fix_autoflake"
kind = "donna.lib.request_action"
```

```
{{ donna.lib.task_variable("autoflake_output") }}
```

1. Fix the Autoflake issues based on the output above within the authorized repair scope.
2. Ensure your changes are saved.
3. `{{ donna.lib.goto("run_autoflake_script") }}`

## Run isort

```toml donna
id = "run_isort_script"
kind = "donna.lib.run_script"
save_stdout_to = "isort_output"
goto_on_success = "run_black_script"
goto_on_failure = "fix_isort"
```

```bash donna script
#!/usr/bin/env bash

mise run format:depmesh:isort 2>&1
```

## Fix isort Issues

```toml donna
id = "fix_isort"
kind = "donna.lib.request_action"
```

```
{{ donna.lib.task_variable("isort_output") }}
```

1. Fix the isort issues based on the output above within the authorized repair scope.
2. Ensure your changes are saved.
3. `{{ donna.lib.goto("run_autoflake_script") }}`

## Run Black

```toml donna
id = "run_black_script"
kind = "donna.lib.run_script"
save_stdout_to = "black_output"
goto_on_success = "check_format_script"
goto_on_failure = "fix_black"
```

```bash donna script
#!/usr/bin/env bash

mise run format:depmesh:black 2>&1
```

## Fix Black Issues

```toml donna
id = "fix_black"
kind = "donna.lib.request_action"
```

```
{{ donna.lib.task_variable("black_output") }}
```

1. Fix the Black issues based on the output above within the authorized repair scope.
2. Ensure your changes are saved.
3. `{{ donna.lib.goto("run_autoflake_script") }}`

## Check formatting

```toml donna
id = "check_format_script"
kind = "donna.lib.run_script"
save_stdout_to = "format_output"
goto_on_success = "run_tach_script"
goto_on_failure = "fix_format"
```

```bash donna script
#!/usr/bin/env bash

mise run check:format 2>&1
```

## Fix formatting issues

```toml donna
id = "fix_format"
kind = "donna.lib.request_action"
```

```
{{ donna.lib.task_variable("format_output") }}
```

1. Fix the formatting issues based on the output above within the authorized repair scope.
2. Ensure your changes are saved.
3. `{{ donna.lib.goto("run_autoflake_script") }}`

## Run Tach

```toml donna
id = "run_tach_script"
kind = "donna.lib.run_script"
save_stdout_to = "tach_output"
goto_on_success = "check_autoflake_script"
goto_on_failure = "fix_tach"
```

```bash donna script
#!/usr/bin/env bash

mise run check:depmesh:tach 2>&1
```

## Fix Tach Issues

```toml donna
id = "fix_tach"
kind = "donna.lib.request_action"
```

```
{{ donna.lib.task_variable("tach_output") }}
```

Fix module-boundary findings according to `./specs/architecture/modules_and_roles.md`, using permitted module dependencies and existing public interfaces.
Ask the developer if the correct dependency direction is unclear.

Ensure your changes are saved.
{{ donna.lib.goto("run_autoflake_script") }}

## Check unused imports and variables with Autoflake

```toml donna
id = "check_autoflake_script"
kind = "donna.lib.run_script"
save_stdout_to = "autoflake_output"
goto_on_success = "run_codespell_script"
goto_on_failure = "fix_autoflake"
```

```bash donna script
#!/usr/bin/env bash

mise run check:depmesh:autoflake 2>&1
```

## Run Codespell

```toml donna
id = "run_codespell_script"
kind = "donna.lib.run_script"
save_stdout_to = "codespell_output"
goto_on_success = "run_flake8_script"
goto_on_failure = "fix_codespell"
```

```bash donna script
#!/usr/bin/env bash

mise run check:spelling 2>&1
```

## Fix Codespell Issues

```toml donna
id = "fix_codespell"
kind = "donna.lib.request_action"
```

```
{{ donna.lib.task_variable("codespell_output") }}
```

Fix clear spelling errors.
Preserve compatibility-sensitive names, serialized values, fixture data, command output expectations, URLs, and compatibility strings unless their contracts permit the correction.
Use the configured spelling allowlist for intentional terminology when available.

Ensure your changes are saved.
{{ donna.lib.goto("run_autoflake_script") }}

## Run Flake8

```toml donna
id = "run_flake8_script"
kind = "donna.lib.run_script"
save_stdout_to = "flake8_output"
goto_on_success = "run_mypy_script"
goto_on_failure = "fix_flake8"
```

```bash donna script
#!/usr/bin/env bash

mise run check:depmesh:flake8 2>&1
```

## Fix Flake8 Issues

```toml donna
id = "fix_flake8"
kind = "donna.lib.request_action"
```

```
{{ donna.lib.task_variable("flake8_output") }}
```

{{ donna.lib.include("@/.harness/workflows/polish/python/flake8.md") }}

Fix the reported issues within the authorized repair scope, save your changes, and rerun the workflow from the first formatter.
{{ donna.lib.goto("run_autoflake_script") }}

## Run Mypy

```toml donna
id = "run_mypy_script"
kind = "donna.lib.run_script"
save_stdout_to = "mypy_output"
goto_on_success = "run_tests_script"
goto_on_failure = "fix_mypy"
```

```bash donna script
#!/usr/bin/env bash

mise run check:depmesh:mypy 2>&1
```

## Fix Mypy Issues

```toml donna
id = "fix_mypy"
kind = "donna.lib.request_action"
```

```
{{ donna.lib.task_variable("mypy_output") }}
```

{{ donna.lib.include("@/.harness/workflows/polish/python/mypy.md") }}

Fix the reported issues within the authorized repair scope, save your changes, and rerun the workflow from the first formatter.
{{ donna.lib.goto("run_autoflake_script") }}

## Run Tests

```toml donna
id = "run_tests_script"
kind = "donna.lib.run_script"
save_stdout_to = "tests_output"
goto_on_success = "finish"
goto_on_failure = "fix_tests"
```

```bash donna script
#!/usr/bin/env bash

mise run depmesh:test 2>&1
```

## Fix Test Issues

```toml donna
id = "fix_tests"
kind = "donna.lib.request_action"
```

```
{{ donna.lib.task_variable("tests_output") }}
```

1. Fix the test failures based on the output above within the authorized repair scope.
2. Ensure your changes are saved.
3. `{{ donna.lib.goto("run_autoflake_script") }}`

## Finish

```toml donna
id = "finish"
kind = "donna.lib.finish"
```

Polishing workflow completed. Report the checks performed, any unavailable checks, and unresolved findings with enough context for the developer to decide the next action.
