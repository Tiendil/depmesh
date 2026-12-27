## Environment

Read, edit, and search repository files on the host.

Invoke mise from the host.
Task definitions determine whether their commands run on the host or in Docker.
Commands that require development dependencies MUST run in Docker through the corresponding mise tasks.

- `mise run depmesh:run -- <command>` — run a command in the development container.
- `mise run depmesh:uv -- <arguments>` — run uv in the development container.
- `mise run depmesh:cli -- <arguments>` — run depmesh from the working tree on the host.
  The task uses the host's `python3` and uv to prepare the locked runtime dependencies automatically.
- `mise run depmesh:test -- <pytest-arguments>` — run tests, including targeted tests, in the development container.

Run `mise run docker:build` after approved development Docker configuration or dependency changes.

The CI, release, and Polish workflows use mise tasks.
Agents MUST use the mise task interface unless an approved workflow or the developer explicitly instructs them otherwise.
