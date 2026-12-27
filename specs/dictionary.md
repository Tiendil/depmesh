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
- `configuration root` — the directory containing the selected configuration file.
- `fileset` — a named collection of file identities.
- `selection expression` — a condition that selects file identities and supplies bindings for each match.
- `binding` — a name paired with a string or the distinguished value `MISSING`.
- `MISSING` — a binding value that represents an absent resolved property.
- `UNBOUND` — the absence of a binding for a name in a match.
- `property definition` — a named string template declared by a fileset.
- `resolved property` — a named nonempty string value that belongs to a member in a particular fileset.
- `relation` — a configured dependency category that connects artifacts and supports queries in two directions.
- `relation id` — the identifier used to query one direction of a configured relation.
- `relation description` — optional text that describes the results of one query direction.
- `check definition` — a named assessment of one relation, declared as a `check` in configuration.
- `check context` — a caller-supplied text value that identifies an independent set of check records in a project's cache.
- `check record` — one named check applied to a canonical source and target with their observed file digests.
- `record identity` — the combination of check name, ordered paths, and file digests used to match a check record within a check context.
- `record ID` — the integer a database assigns to a stored check record.
- `check result` — a status other than `pending` and an optional report for a check record.
- `final status` — a status that the active check definition designates as completing the assessment of the recorded file versions.
- `processor` — a named part of a check definition that accepts specified input statuses and declares the possible output statuses for each record.
- `automatic transition` — a change from an input status of a processor to one of its output statuses.
- `batch` — the check records supplied together to one processor in a single invocation.
- `dispatch` — one record supplied to a processor as part of a batch.
- `current record` — a record matched by a scan and still valid according to the observations made so far.
- `obsolete record` — a record retained after invalidation, with or without a result.
- `queue` — the current pending records of configured checks in the selected check context, in processing order.
- `frontier` — the matching current records that can be processed first under the precedence rules for checks.
- `rule` — a declaration that establishes a relation between artifacts selected by its source and target expressions.
- `protocol` — a CLI output contract selected by `--protocol`.
- `human protocol` — output protocol optimized for terminal users.
- `llm protocol` — output protocol optimized for coding agents that invoke `depmesh` as a tool.
- `automation protocol` — output protocol optimized for programs; output is serialized as JSON Lines.
- `expected error` — an operational failure represented by an `EnvironmentError` model and returned through `Result`, both provided by `llm_tool_cli`, including Depmesh-owned and library-owned errors.
- `warning` — a non-fatal problem discovered while processing a request.
