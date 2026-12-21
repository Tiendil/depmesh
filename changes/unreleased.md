
### Migration

- Run `depmesh skill migration-2-to-3` to upgrade a version 2 configuration. Rename any relation IDs, check names, or property names that start with a digit and update their references. Set `version = 3` even if no names changed.
- For older files, run `depmesh skill migrations` and follow each step in order.

### Changes

- Allowed uppercase ASCII letters in relation IDs, check names, and property names, and dots and hyphens after the first character.
- Added optional named checks for either direction of a relation, with validation during configuration loading.
- Added an optional ordered `statuses` array to each check and reserved `pending` for assessments without a result.
- Added optional `prerequisites` to check definitions and validated references to other checks during configuration loading.
- Added the optional `file_selectors` table for declaring named commands without running them during configuration loading.
- Added per-check modes with a file selector or `all`, a pair selection policy, and an overridable `default` mode.
- Added `depmesh.checks.run_file_selector` to run a configured command and validate its output.
- Upgraded `llm-tool-cli` to 0.3.12 and reused parsed glob patterns during file discovery.
