# Entity architecture

## Goal of the document

This document describes project entities and cross-module data.

## Scope

This specification applies to Python data structures representing Depmesh concepts.
Concrete CLI record formats, discovery algorithms, and behavioral validation rules are out of scope.

## Dictionary

- `entity` — a typed object representing a project concept.
- `data entity` — an entity carrying structured data or parsed intent, with behavior local to its fields.
- `domain entity` — an entity owning application operations or state transitions beyond pure operations on its fields.

## Entity behavior

Data entity behavior SHOULD be pure and local to its fields.
Data entities and model validators MUST NOT access the filesystem or execute processes.
They MUST NOT discover configuration or artifacts, or load workspaces.
Data entities MUST NOT read invocation context or write terminal output.

Introducing a domain entity or converting a data entity into a domain entity MUST have explicit developer approval before implementation.
Domain entities MAY own operations, invariants, and state transitions, including validating related objects.
They SHOULD hide infrastructure behind typed collaborators or module boundaries and MAY coordinate through invocation context.
An entity directly interacting with an external resource MUST belong to that resource's module and SHOULD represent it explicitly.
Entities MUST NOT directly perform unrelated infrastructure work.

Validation that requires external operations MUST remain outside model validation, in the owning behavior or boundary layer.
Invalid input MUST follow `./specs/architecture/errors.md` and MUST NOT produce partially valid entities.
Entity ownership and public imports follow `./specs/architecture/modules_and_roles.md`.

## Pydantic baseline

Structured entities SHOULD use Pydantic v2.
Depmesh MUST directly use reusable entity infrastructure from `llm_tool_cli.core`, including `llm_tool_cli.core.entities.BaseEntity`, without local replacements, wrappers, or compatibility re-exports.
The shared base follows the Model conventions in `specs/architecture/entities.md` in `llm-tool-cli`.
Entities SHOULD inherit that base unless direct Pydantic use has a concrete reason, such as an external data shape or third-party model contract.

Models SHOULD use Pydantic fields and validators for constraints, defaults, discriminators, and invariants.
Boundary code SHOULD use Pydantic serialization methods explicitly.
Small internal helpers MAY use plain classes when Pydantic adds no practical value, following `./specs/python/language.md`.
Data structures MUST NOT use `dataclasses.dataclass`.

## Enumeration conventions

String-valued enums MUST use `enum.StrEnum`.
Integer-valued enums used in external contracts or persisted representations MUST use `enum.IntEnum`.
Code MUST NOT combine `str` or `int` with `enum.Enum` as base classes.

## Configuration and CLI entities

Configuration entities MAY represent parsed TOML and reference validated domain concepts.
They SHOULD reject malformed input with Pydantic before lower layers and MUST preserve useful diagnostic context.
Configuration entities MUST NOT evaluate artifact sources.

CLI entities MUST represent parsed command selection and options before execution, independently of output.
They MUST NOT contain rendered output or execute commands.

## Serialization boundaries

Domain, discovery, workspace, and CLI entities SHOULD NOT depend on concrete protocol record shapes.
Serialized representations SHOULD be write-only, with explicit boundary serialization rather than incidental dump shapes used by domain behavior.
Metadata dictionaries MUST use stable structured keys and MUST NOT contain terminal formatting.
