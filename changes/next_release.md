
This is a complete rebuild of Depmesh based on usage experience of its first version.

### Migration

- Run `depmesh skill migrations` for instructions on upgrading `depmesh.toml` to version 2.
- Replace `deps` with `dependencies` and `rels` with `relations`.
- In automation, handle multiple configuration errors and their individual error codes.

### Changes

- Introduced named filesets and bidirectional rules.
- Added `depmesh filesets list` to list filesets and `depmesh filesets inspect` to show memberships and properties.
- Enabled queries for missing paths and discovery of missing dependencies by exact path.
- Added suggested fixes for declaration errors and identified rules by relation ID and expression in diagnostics.
- Reused fileset discovery results across rules and inputs within each query.
- Updated `llm-tool-cli` to 0.3.10.
