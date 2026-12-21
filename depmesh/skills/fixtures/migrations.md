# `depmesh` Configuration Migrations

Migration skills print instructions and leave your files unchanged.

## When to Migrate

Compare the `version` field in your configuration file with the version shown by `depmesh -p llm skill configuration`. The `depmesh version` command reports the package release.

- **Older version** — Start with the step that matches your file's version.
- **Current version** — No migration is needed.
- **Newer version** — Stop and use a Depmesh release that supports the file. Do not lower its version.
- **Missing or invalid version** — Confirm the starting version before choosing a step.

## Available Steps

- **1 → 2** — `depmesh -p llm skill migration-1-to-2`
- **2 → 3** — `depmesh -p llm skill migration-2-to-3`

## Apply the Steps in Order

1. Keep a recoverable copy of the original, including uncommitted edits. Record each relation's IDs and descriptions. For representative inputs, record the expected dependencies in both directions and examples that must stay unrelated. Use existing results, project tests or the old rules to establish these expectations.
2. Read and apply every step in ascending order until you reach the supported version. Stop if a step is missing. Change the version field only after making that step's edits. An intermediate format may be unreadable by the installed Depmesh. Continue with the next documented step and validate the final format.
3. Keep project terminology, useful comments and custom rules. If a change would add or remove a relationship, explain the difference and ask the developer how to proceed before making it.

## Verify the Result

Run `depmesh -p llm relations` and compare the IDs and descriptions. Inspect representative files with `depmesh -p llm filesets inspect ARTIFACT...`. Run `depmesh -p llm dependencies -r RELATION ARTIFACT` separately for each direction and each input, including expected exclusions.

Migration succeeds when the queries preserve the project's intended relationships. Report the checks, any approved behavior changes and any unresolved differences. If a check fails, keep the original available for recovery.

Check the release changelog separately for changes to scripts, CLI commands and output protocols.
