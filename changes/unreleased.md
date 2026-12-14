
### Migration

- Convert `depmesh.toml` to version 2. Define exact paths and glob patterns in named filesets. Declare both direction IDs together and write each rule with the canonical ID, `source`, and `target`. See `depmesh skill configuration` for examples.
- Write configured glob patterns relative to the project root, with an optional `@/` prefix.
- Replace `deps` with `dependencies` and `rels` with `relations` in Depmesh invocations.

### Changes

- Update `llm-tool-cli` to 0.3.8.
- Query both directions from the same fileset rules. Queries accept missing paths as inputs. An exact selection can return a missing file when the path satisfies the full selection expression.
- List fileset definitions with `depmesh filesets list` and inspect artifact memberships and resolved properties with `depmesh filesets inspect`.
- Generate a version 2 starter configuration with `depmesh init`.
- Reuse fileset discovery across rules and input artifacts in a single dependency command.
