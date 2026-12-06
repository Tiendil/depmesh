### `depmesh`

`depmesh` — a tool for discovering dependencies between project artifacts.

Agents MUST use `depmesh` to discover dependency types supported by its configuration.

The `governed_by` relation identifies the specifications that govern an artifact.
Agents MUST read each returned specification in full before making decisions about the artifact, reviewing it, or changing it.
Agents MUST follow the applicable requirements in those specifications.

Depmesh uses its own working-tree CLI for harness queries.
Agents MUST run depmesh through the Docker-backed mise task, not an installed host release:

```bash
mise run depmesh:cli -- -p llm dependencies --relation governed_by @/path/to/artifact
```

At the start of each work session, read the `depmesh` usage instructions:

```bash
mise run depmesh:cli -- -p llm skill usage
```
