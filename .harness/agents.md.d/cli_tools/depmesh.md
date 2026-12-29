### `depmesh`

`depmesh` — a tool for discovering dependencies between project artifacts.

Agents MUST use `depmesh` to discover dependency types supported by its configuration.

Agents SHOULD look for opportunities to improve dependency discovery through `depmesh`.

When the project's structure or dependencies change, agents SHOULD review and update the `depmesh` configuration to maintain full coverage of dependencies within existing relations.

Agents MUST obtain the developer's permission before adding a new relation.

Agents SHOULD propose a new relation only when all of the following conditions hold.

- The changes being made introduce a kind of dependency between files that is new to the project.
- No existing relation represents this kind of dependency.
- Discovering dependencies through the relation would help agents perform their work.
- The relation is straightforward to express in `depmesh`.
- Project contracts, conventions, or explicit declarations establish the relation.

When in doubt about whether a new relation is warranted, agents SHOULD refrain from proposing it.

Agents MUST run `mise run depmesh:cli -- -p llm dependencies @/path/to/artifact` before making decisions about the artifact, reviewing it, or changing it.
`@/path/to/artifact` is a project root-relative path to the artifact being queried.
Agents MUST follow the applicable requirements in returned relations.

Agents MUST use `mise run depmesh:cli` for harness queries so they run the working-tree CLI.

At the start of each work session, read the `depmesh` usage instructions:

```bash
mise run depmesh:cli -- -p llm skill usage
```

#### Inconsistency checks

When the developer requests an inconsistency check, use `depmesh checks process --check incremental_consistency --scan`.
Run it from the working tree with the agent protocol.

```bash
mise run depmesh:cli -- -p llm checks process --check incremental_consistency --scan
```

This checks tracked changes against local `main`, including staged and unstaged edits.
Depmesh reuses results for unchanged file pairs even when `main` moves.
For a full check independent of Git, replace `incremental_consistency` with `strict_consistency`.
Use `--jobs N` to override the project default of 20 concurrent Codex sessions.

Follow each Depmesh action request. In completion commands, replace `depmesh` with `mise run depmesh:cli --`.
After a fix, rerun the check with `--scan` without completing the request for the old files.
If all errors are `stale_record`, rerun the same check with `--scan`.
