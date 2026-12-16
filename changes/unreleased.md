
### Migration

- Convert `depmesh.toml` to version 2. Start with `depmesh skill migrations` and follow `depmesh skill migration-1-to-2`. Define exact paths and glob patterns in named filesets. Declare each relation in a table named by its canonical ID. The starter uses `[relations.governs]` with `reverse_id = "governed_by"`. Write rules from specification to artifact, for example `rules = ["python_spec => python_files"]`.
- Write configured glob patterns relative to the project root, with an optional `@/` prefix.
- When several filesets use the same exact path or glob matcher, declare the selector in one fileset and reference that fileset from the others. Expose capture-derived values as properties for consumers that need to bind them with scoped selectors.
- Remove duplicate operands from each union.
- Define each repeated fixed group in one named fileset and reference it from other filesets and rule endpoints. If a consumer needs captures, expose them as properties and bind them with a scoped property selector.
- Use one property name per binding and reference form for direct copies. When every binding source is a scoped selector of the same resolved property name, use that name on the copy.
- Replace `deps` with `dependencies` and `rels` with `relations` in Depmesh invocations.
- Read all error records when handling configuration failures in automation. Declaration errors now use specific codes such as `duplicate_physical_selector` and `unknown_fileset`. Schema failures still use `config_validation_failed`.

### Changes

- Add built-in migration guides for upgrading existing Depmesh configurations. Errors for missing or unsupported configuration versions now point to `depmesh skill migrations`.
- Update `llm-tool-cli` to 0.3.10.
- Report each declaration error with its own context and corrective guidance during project loading and `init`.
- Reject duplicate exact paths and equivalent glob matchers across filesets when loading configuration.
- Reject duplicate normalized operands within a union when loading configuration.
- Reject repeated fixed groups at any nesting level in fileset definitions and rule endpoints when loading configuration.
- Validate property names for direct binding copies when loading configuration.
- Identify rules in diagnostics by their full expression and canonical relation ID.
- Query both directions from the same fileset rules. Queries accept missing paths as inputs. An exact selection can return a missing file when the path satisfies the full selection expression.
- List fileset definitions with `depmesh filesets list` and inspect artifact memberships and resolved properties with `depmesh filesets inspect`.
- Generate a version 2 starter configuration with `depmesh init`.
- Reuse fileset discovery across rules and input artifacts in a single dependency command.
