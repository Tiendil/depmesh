
### Migration

- Convert `depmesh.toml` to version 2. Move glob patterns into named filesets. Declare both direction IDs together and write each rule with the canonical ID, `source`, and `target`. See `depmesh skill configuration` for examples.

### Changes

- Update `llm-tool-cli` to 0.3.5.
- Query both directions from the same fileset rules. Queries accept missing paths as inputs and can return missing files selected by exact paths.
- List fileset definitions with `depmesh filesets list` and inspect artifact memberships and resolved properties with `depmesh filesets inspect`.
- Generate a version 2 starter configuration with `depmesh init`.
