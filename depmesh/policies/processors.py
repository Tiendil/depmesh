"""Resolve processor kinds at the configuration boundary without running a batch."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from importlib import import_module
from typing import TYPE_CHECKING

from llm_tool_cli.core.entities import Identifier

if TYPE_CHECKING:
    from depmesh.policies.entities import ActionRequestConfig, ProcessorConfig, ProcessorKind

BUILTIN_PROCESSORS = "depmesh.lib.processors"


def processor_module_name(kind: ProcessorKind) -> str:
    """A short name always belongs to the built-in namespace."""
    return kind if "." in kind else f"{BUILTIN_PROCESSORS}.{kind}"


def parse_processor(value: object) -> ProcessorConfig | ActionRequestConfig:
    """Select the concrete settings model before validating a named processor."""
    # PolicyDefinition uses this parser as part of its field definition.
    from depmesh.policies.entities import ActionRequestConfig, ProcessorConfig, ProcessorKind

    kind: object
    if isinstance(value, (ProcessorConfig, ActionRequestConfig)):
        kind = value.kind
    elif isinstance(value, Mapping):
        kind = value.get("kind")
    else:
        raise ValueError("expected a processor table")
    if not isinstance(kind, str) or not all(Identifier.is_valid(part) for part in kind.split(".")):
        raise ValueError("processor kind must be a built-in name or an absolute dotted module name")

    if kind == "action_request":
        return ActionRequestConfig.model_validate(value)

    path = processor_module_name(ProcessorKind(kind))
    try:
        module = import_module(path)
    except ModuleNotFoundError as error:
        if error.name == path or (error.name and path.startswith(f"{error.name}.")):
            hint = (
                "Make the module importable in Depmesh's Python environment."
                if "." in kind
                else "Use an absolute dotted module name for a custom processor."
            )
            raise ValueError(f"unknown processor kind {kind!r} (module {path!r}). {hint}") from error
        raise ValueError(f"cannot import processor {kind!r}: {error}") from error
    except Exception as error:
        # A configured module can fail while initializing, before it exposes its interface.
        raise ValueError(f"cannot import processor {kind!r}: {error}") from error

    config = getattr(module, "Config", None)
    if not isinstance(config, type) or not issubclass(config, ProcessorConfig):
        raise ValueError(f"processor {kind!r} must export a Config model derived from ProcessorConfig")
    run = getattr(module, "run", None)
    if not callable(run):
        raise ValueError(f"processor {kind!r} must export run(name, processor, batch)")
    try:
        inspect.signature(run).bind(None, None, None)
    except (TypeError, ValueError) as error:
        raise ValueError(f"processor {kind!r} must export run(name, processor, batch)") from error
    if any(
        inspect.iscoroutinefunction(function)
        or inspect.isasyncgenfunction(function)
        or inspect.isgeneratorfunction(function)
        for function in (run, getattr(run, "__call__", None))
    ):
        raise ValueError(f"processor {kind!r} must export a synchronous run(name, processor, batch)")

    if path.startswith(f"{BUILTIN_PROCESSORS}."):
        return config.model_validate(value)

    # A third-party model can override inherited validation, including the module name used at dispatch.
    shared = ProcessorConfig.model_validate(value, extra="ignore")
    processor = config.model_validate(value, extra="forbid")
    for field in ProcessorConfig.model_fields:
        if getattr(processor, field) != getattr(shared, field):
            raise ValueError(f"processor {kind!r} changed the shared setting {field!r}")
    return processor
