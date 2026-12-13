# Skill Fixtures

## Goal of the document

This document describes packaged Markdown documentation printed by `depmesh skill`.

## Scope

This specification covers built-in skill fixtures.
The following are out of scope:

- exact prose.
- CLI parsing.
- rendering.
- configuration semantics beyond examples.
- external agent-skill installation.

## Availability

Built-in skill documentation MUST be included in the installed distribution and be available without project configuration.

## Fixture set

Every document offered by the skill command MUST have packaged Markdown content.
Required document names MUST follow `specs/behavior/cli.md`; their content requirements follow below.
Each fixture MUST start with one h1 identifying Depmesh and the document's subject.

## Usage fixture

Usage MUST describe:

- command invocation/output and protocols.
- canonical and reverse relation queries.
- listing filesets and inspecting artifact memberships.
- missing dependency markers in text output and file state in automation records.
- root discovery and `--config`.
- root-anchored project artifact ids.
- access to other skills.

It MUST NOT describe configuration syntax beyond documentation commands or tell agents when/why to use Depmesh; that decision belongs to the user/workflow.

## Configuration fixture

Configuration MUST describe `depmesh.toml`, the configuration root, and the version 2 syntax using schema-compatible examples.
It MUST explain the following.

- Paired relation IDs and rules with shared variables.
- The selection expression language, fileset composition, and the forms permitted in fileset definitions and rule endpoints.
- Unambiguous matching for overlapping selections.
- Member properties scoped to a fileset and the built-in identity selector.
- Constant and derived property definitions, including glob captures and required and optional template references.
- Optional bindings and the distinct meanings of missing properties, empty strings, and unbound names.

The fixture SHOULD show how a minimal configuration builds on the generated starter and how to validate configuration changes using CLI commands.

## Initialization fixture

Initialization MUST explain:

- `depmesh init`.
- no overwrite.
- `--config` target/root selection.
- configuration-only creation.
- the version 2 starter configuration.
- choosing semantic filesets before writing relation rules.

It SHOULD guide starter review/filling and validation using current commands.
It SHOULD provide rule-writing guidance and descriptions focused on the returned files and the queried artifact's role.
`artifact` SHOULD be the default term for the queried file.
Use a more specific role for that file when the description calls the returned files artifacts.
Examples SHOULD include governance and predictable test mapping.

## Style

Fixtures MUST be self-contained tool documentation, without requiring source/spec inspection for usage.
They SHOULD use concise Markdown, prefer implemented stable behavior, and use `depmesh -p llm ...` for agent-facing commands.
Examples SHOULD cover:

- commands.
- TOML.
- output.
