## Environment

Read, edit, and search repository files on the host.

Invoke mise from the host.
Task definitions determine whether their commands run on the host or in Docker.
Commands that execute the working-tree depmesh or require its development dependencies MUST run in Docker through the corresponding mise tasks.

- `mise run depmesh:run -- <command>` — run a command in the development container.
- `mise run depmesh:uv -- <arguments>` — run uv in the development container.
- `mise run depmesh:cli -- <arguments>` — run depmesh from the working tree in the development container.
- `mise run depmesh:test -- <pytest-arguments>` — run tests, including targeted tests, in the development container.

Run `mise run docker:build` after approved development Docker configuration or dependency changes.

The Polish workflow uses mise tasks.
The existing scripts remain in use by CI and some task implementations.
Agents MUST use the mise task interface unless an approved workflow or the developer explicitly instructs them otherwise.
