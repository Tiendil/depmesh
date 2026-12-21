from __future__ import annotations

from depmesh.core import errors as core_errors


class InternalError(core_errors.InternalError):
    """Root for internal domain failures."""


class EnvironmentError(core_errors.EnvironmentError):
    """Root for expected domain failures."""


class InvalidIdentifier(InternalError):
    message_template = "Invalid identifier {value!r}."


class InvalidIdentifierFormat(EnvironmentError):
    code: str = "invalid_identifier_format"
    message: str = (
        "Invalid {error.id_type} {error.value!r}. Start with an ASCII letter or underscore. "
        "Use only ASCII letters, digits, underscores, dots or hyphens after that."
    )
    id_type: str
    value: str
