from __future__ import annotations

from collections.abc import Iterable

from depmesh.filesets.entities import BindingName, Bindings, BindingValue


def restrict_bindings(bindings: Bindings, names: frozenset[BindingName]) -> Bindings:
    return {name: value for name, value in bindings.items() if name in names}


def merge_bindings(matches: Iterable[Bindings]) -> Bindings | None:
    """Combine compatible assignments, or return no match on conflict."""
    merged: dict[BindingName, BindingValue] = {}
    for bindings in matches:
        for name, value in bindings.items():
            if name in merged and merged[name] != value:
                return None
            merged[name] = value
    return merged
