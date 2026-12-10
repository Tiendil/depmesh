# Depmesh modules and roles

## Goal of the document

This document describes Depmesh's package layout, roles, and dependency rules.

## Scope

This specification applies to Python source files under `./depmesh/`, their import boundaries, and ownership of packaged skill and configuration resources.
It also defines test-support access from the repository's `conftest.py`.
Observable behavior and repository utility code outside the application package are out of scope.

## File and package layout

The layout follows `./specs/programming/modules_and_roles.md`.
All Depmesh application code MUST belong under `./depmesh/`.
Each declared module MUST use the Python package whose source path corresponds to its fully qualified module name.

## Modules

The `depmesh` root module owns application startup.
The following modules are its direct children.

- `depmesh.core` owns project error bases and domain-independent utilities.
- `depmesh.domain` owns universal Depmesh concepts and pure shared logic.
  It MUST NOT contain narrower subsystem concepts merely because multiple modules use them.
  It MUST remain independent of subsystem rules, configuration and workspace specifics, and CLI and rendering concerns.
- `depmesh.discovery` owns dependency rules, predicate matching, templates and captures, artifact source evaluation, dependency queries, and contextual warnings.
- `depmesh.filesets` owns named filesets, selection expressions, bindings, property definitions and resolution, membership, and member discovery.
  It MUST remain independent of relation rules, workspace loading, and CLI and rendering concerns.
- `depmesh.workspace` owns the configuration schema, workspace compilation, and the starter configuration under `depmesh/workspace/fixtures/`.
- `depmesh.protocol` owns dependency and relation cells and their application-specific projections.
- `depmesh.runtime` owns command-level input normalization, relation selection, cross-input aggregation and ordering, result-cell submission, and relation listing.
  It MUST NOT parse CLI arguments, select the output protocol, or write output.
- `depmesh.skills` owns skill document definitions and packaged Markdown under `depmesh/skills/fixtures/`.
- `depmesh.cli` owns argument parsing, runtime invocation, and integration with shared output and error handling.

The `depmesh.discovery.predicates` and `depmesh.discovery.sources` packages are internal component families owned directly by `depmesh.discovery`, not separate architectural modules.
The `depmesh.filesets.selections` package is an internal component family owned directly by `depmesh.filesets`, not a separate architectural module.

## Roles

Role placement paths are relative to the root of the most specific owning module.

- **Tests** — Python files below directories named `tests` contain colocated tests and test support code.
- **Entities** — `entities.py` files outside test directories define the module's types, entities, and semantic values.
  Within `depmesh.filesets`, `catalog.py` and Python files directly inside `selections/` also have this role.
- **Errors** — `errors.py` directly inside a declared module defines its error models and internal exceptions, following `./specs/architecture/errors.md`.
- **Public** — `__init__.py`, `application.py`, `query.py`, `cells.py`, and `commands.py` directly inside a declared module expose module-specific interfaces.
- **Private** — All other Python files contain implementation or initialization code for their owning module.

Depmesh follows the DTO-centric architecture in `./specs/programming/dto.md`.

A rich domain entity owns application operations or state transitions beyond pure operations on its fields.
Introducing a rich domain entity or converting a DTO into one MUST have explicit developer approval before implementation.

## Permitted module and role pairs

Every declared module MAY contain files with the Public, Private, and Tests roles.

- `cli`, `domain`, `discovery`, `filesets`, `workspace`, and `skills` MAY also use Entities.
- `core`, `discovery`, and `filesets` MAY also use Errors.

## Dependencies and public interfaces

These rules apply to direct Python imports, including imports used only for static type checking.

### Public interfaces

Cross-module production imports MUST use files with the Public or Errors role or module-root `entities.py` files.
These interfaces expose definitions owned by their module, not incidental imports or private implementation details.
Other production files MAY be imported only within their owning module.
An explicit `__all__` re-export is a documented facade at the file's declared visibility.
Named imports follow `./specs/python/language.md`.
The existing `depmesh.protocol.SkillDocument` facade exposes the definition owned by `depmesh.skills.entities`.

The `tests.make`, `tests.helpers`, and `tests.fixtures` submodules are interfaces for test-only reuse, subject to module dependency rules.
The repository's `conftest.py` MAY import those interfaces as the pytest entrypoint outside the application layout.
Production code MUST NOT import test code.

### Role dependencies

Within the same module, imports between files with the same role are allowed.
Other same-module imports are allowed only in the following directions.

- Public and Private — Public, Private, Entities, and Errors.
- Entities — Private and Errors.
- Errors — Entities.
- Tests — all roles.

## Module kinds

### Definitions

- **Edge modules** adapt external invocations to application operations.
- **Coordination modules** combine lower-level capabilities to perform complete application operations.
- **Projection modules** convert application results into external representations without delivering them.
- **Domain-level modules** implement application capabilities independently of command invocation and output projection.
- **Foundational modules** provide shared technical infrastructure, universal domain concepts, or independent supporting definitions and resources.

### Membership

The following kinds are ordered from the highest to the lowest dependency layer.

- Edge — `depmesh.cli`.
- Coordination — `depmesh.runtime`.
- Projection — `depmesh.protocol`.
- Domain-level — `depmesh.workspace`, `depmesh.discovery`, and `depmesh.filesets`.
- Foundational — `depmesh.domain`, `depmesh.skills`, and `depmesh.core`.

The root startup module `depmesh` is outside the declared kinds and follows the explicit startup dependency rule below.

## Module dependencies

Module dependencies MUST go to a module of the same kind or a lower kind, subject to the public-interface and role rules.
Every permitted direct module dependency MUST be declared explicitly in `tach.toml`.
Tach MUST enforce the declared module paths and an acyclic dependency graph.
The layers in `tach.toml` MUST preserve the order between module kinds and MAY define finer dependency layers within a kind.
Within the domain-level kind, `depmesh.filesets` MUST be below both `depmesh.discovery` and `depmesh.workspace`.

The startup module MAY depend only on `depmesh.cli`.
Tach represents its `__main__.py` separately as `depmesh.__main__`.
Other modules MUST NOT depend on the startup module.

## Integration with llm-tool-cli

Depmesh MUST directly use the reusable `llm_tool_cli` infrastructure, following the applicable consumer contracts in `specs/architecture/modules_layout.md` in `llm-tool-cli`.
Depmesh MUST NOT duplicate these facilities or introduce wrappers that merely forward shared calls.
Depmesh MUST directly use `llm_tool_cli.core.entities.BaseEntity` as the shared base class under the Pydantic DTO foundation in `./specs/python/libs/pydantic.dto_foundation.md`.

CLI code MUST directly use shared application construction, command scope, and project-loading scope.
The skill, version, and initialization commands MUST use the corresponding shared registration functions.
Depmesh supplies the identity, document definitions, schema, and template defined by its own specifications.

Command-facing runtime operations MUST submit complete logic cells directly to shared output and return `Result[None]` when no other value is useful.
Internal discovery and workspace APIs MAY return typed data.
CLI code MUST NOT query rules, aggregate results, inspect cell payloads or warning storage, or assemble domain payloads.
Artifact sources MUST submit warning cells directly to shared output while retaining typed query results.

Logic cells MUST carry projection data without runtime-state reads or output writes.
Prepared content with identical payloads across protocols, including relation cells, MUST use shared content cells that prohibit journaling.
Dependency-result cells MUST prohibit journal delivery in their types and construction and MUST NOT implement journal record conversion.
Only `depmesh.protocol` and `depmesh.cli` MAY depend on protocol-specific formatter implementations; constructing typed logic cells is not such formatting.

Tests of output-producing domain code MUST use a fresh function-scoped collecting emitter and restore the previous emitter scope.
CLI tests MUST use the setup and finalization provided by `llm_tool_cli` without resetting application buffers themselves.
Tests SHOULD reuse the automation payload and error assertion helpers provided by `llm_tool_cli` when applicable.

The workspace MUST use shared strict version validation with Depmesh's supported versions and defaults.
It MUST compile the validated configuration yielded by the shared project scope.
Compiled workspaces MUST contain domain relations and compiled rules independent of the input file shape and without copies of the active project path or root.
Runtime query operations MUST receive the compiled workspace explicitly and read the active project root from shared project settings.

Discovery MUST use `llm_tool_cli.paths` for path and glob processing and enumeration.
It MUST use shared capture validation during schema loading and shared glob matching after template substitution.
Depmesh owns template substitution, capture-to-output binding, and contextual warnings.
