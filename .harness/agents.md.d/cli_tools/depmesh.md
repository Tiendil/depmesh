### `depmesh`

`depmesh` — a tool for discovering dependencies between project artifacts.

Agents MUST use `depmesh` to discover dependency types supported by its configuration.

Agents MUST run `mise run depmesh:cli -- -p llm dependencies @/path/to/artifact` before making decisions about the artifact, reviewing it, or changing it.
`@/path/to/artifact` is a project root-relative path to the artifact being queried.
Agents MUST follow the applicable requirements in returned relations.

Depmesh uses its own working-tree CLI for harness queries.
Agents MUST run depmesh through the Docker-backed mise task, not an installed host release.

At the start of each work session, read the `depmesh` usage instructions:

```bash
mise run depmesh:cli -- -p llm skill usage
```
