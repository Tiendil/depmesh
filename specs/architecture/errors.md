# Error architecture

## Goal of the document

This document describes the architecture of failure handling.

## Scope

This specification applies to error and warning architecture in `depmesh/` and `conftest.py`.

## Shared contracts

Depmesh MUST use the shared error-model, result, propagation, and non-fatal problem contracts in `specs/architecture/errors.md` in the version of `llm-tool-cli` used by Depmesh.
Depmesh MUST report non-fatal problems through the shared warning cells.

## Project error definitions

`depmesh.core.errors` MUST own Depmesh's `EnvironmentError` and `InternalError` roots, which MUST inherit their corresponding types in `llm_tool_cli.core.errors`.
Depmesh-owned error types MUST derive from the corresponding Depmesh root.
The environment-error root MUST inherit the shared default exit status without overriding it.
Top-level error-owning modules SHOULD define category roots deriving from the corresponding Depmesh core root.
Category roots MUST use the names `EnvironmentError` or `InternalError` according to their category.
Distinct Depmesh failure cases SHOULD have concrete subclasses.
Concrete error class names SHOULD be short and descriptive, omitting redundant suffixes when their category remains clear.
Leaf error classes SHOULD declare their messages and any corrective guidance.
Call sites SHOULD supply only varying diagnostic context.

## Predicate matching

Predicate matching is exempt from the [result-returning interface convention](../python/errors.results.md): it MUST return captures or `None` and MAY raise evaluation failures.
Predicate compositions MUST propagate evaluation failures rather than treat them as non-matches.
Result-returning callers MUST recover helper error values within their propagation scope; unrelated matching exceptions MAY propagate unchanged.
