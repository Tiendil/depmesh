from __future__ import annotations

import re
from typing import ClassVar, Self

from llm_tool_cli.core.result import Err, Ok, Result
from pydantic_core import PydanticCustomError, core_schema

from depmesh.domain import errors

_PATTERN = r"[A-Za-z_][A-Za-z0-9._-]*"


# TODO: Replace this local copy of Donna's Identifier when llm_tool_cli provides the shared type.
class Identifier(str):
    __slots__ = ()

    label: ClassVar[str] = "identifier"

    def __new__(cls, value: str) -> Self:
        if not cls.validate(value):
            raise errors.InvalidIdentifier(details={"value": value})
        return super().__new__(cls, value)

    @classmethod
    def validate(cls, value: object) -> bool:
        return isinstance(value, str) and re.fullmatch(_PATTERN, value) is not None

    @classmethod
    def parse(cls, text: str) -> Result[Self]:
        """Parse external input and report invalid syntax as an expected failure."""
        if not cls.validate(text):
            value = text if isinstance(text, str) else repr(text)
            return Err([errors.InvalidIdentifierFormat(id_type=cls.label, value=value)])
        return Ok(super().__new__(cls, text))

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type: object, handler: object) -> core_schema.CoreSchema:
        def validate(value: object) -> Identifier:
            if isinstance(value, cls):
                return value
            if not isinstance(value, str):
                raise PydanticCustomError("string_type", "Expected a string for {label}.", {"label": cls.label})
            result = cls.parse(value)
            if result.is_err():
                (error,) = result.unwrap_err()
                raise PydanticCustomError(error.code, "{message}", {"message": error.format_message()})
            return result.unwrap()

        return core_schema.no_info_plain_validator_function(
            validate,
            json_schema_input_schema=core_schema.str_schema(pattern=f"^{_PATTERN}$"),
            serialization=core_schema.to_string_ser_schema(),
        )
