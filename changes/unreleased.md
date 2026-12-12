
### Migration

- Convert `depmesh.toml` to version 2. Define named filesets for the files each rule selects. Declare both direction IDs together and write each rule with the canonical ID, `source`, and `target`. See `depmesh skill configuration` for examples.

### Changes

- Update `llm-tool-cli` to 0.3.4 and use its shared configuration base.
- Query both directions of a relation from the same fileset rules. Queries accept prospective paths as inputs and return existing regular files.
- List fileset definitions with `depmesh filesets list` and inspect artifact memberships and resolved properties with `depmesh filesets inspect`.
- Generate a version 2 starter configuration with `depmesh init`.
