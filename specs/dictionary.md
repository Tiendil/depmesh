# Dictionary

## Goal of the document

This document describes project-specific terminology shared by multiple specifications.

## Scope

The scope of this specification is limited to project-specific terminology.

The following topics are out of scope:

- detailed behavior.
- implementation requirements.
- configuration schemas.

## Terms

- `artifact` — an entity whose dependencies can be queried by `depmesh`.
  Artifacts are currently identified by project paths, but the concept is not limited to path-based identifiers.
- `dependency` — an artifact related to an input artifact by a configured relation.
- `relation` — a configured single-direction dependency category that connects artifacts.
- `relation id` — the identifier used to select a configured relation.
- `relation description` — optional text configured for a relation and rendered in outputs that need explanatory context.
- `protocol` — a CLI output contract selected by `--protocol`.
- `human protocol` — output protocol optimized for terminal users.
- `llm protocol` — output protocol optimized for coding agents that invoke `depmesh` as a tool.
- `automation protocol` — output protocol optimized for programs; output is serialized as JSON Lines.
- `expected error` — an operational failure represented by an `EnvironmentError` model and returned through `Result`, both provided by `llm_tool_cli`, including Depmesh-owned and library-owned errors.
- `warning` — a non-fatal problem discovered while processing a request.
