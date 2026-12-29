"""Parse selection and rule expressions during configuration validation."""

from __future__ import annotations

import json
import re
from typing import Annotated, Never

import pydantic
from llm_tool_cli.paths import ProjectPathId, normalize_project_path_id

from depmesh.filesets import (
    DifferenceSelection,
    ExactPathSelection,
    FilesetSelection,
    GlobSelection,
    IntersectionSelection,
    PropertySelection,
    SelectionExpression,
    UnionSelection,
)
from depmesh.filesets.entities import (
    MISSING,
    BindingName,
    FilesetName,
    LiteralConstraint,
    MissingValue,
    PropertyConstraint,
    PropertyName,
    PropertyValue,
    VariableConstraint,
)

# A class may start with a negation and a literal closing bracket. Neither
# can close the class. Operators within the class belong to the pattern.
_CLASS = r"\[!?+\]?+[^]/]*\]"
_PATH = re.compile(r"@/(?:" + _CLASS + r'|[^\s()|&"])*')
_GLOB = re.compile(r"[*?]|" + _CLASS)
_FILESET_TOKEN = re.compile(r'[^\s()|&"=\[\]]+')
_PROPERTY_TOKEN = re.compile(r"[^\s=\[\],]+")
_VARIABLE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\??")
_JSON = json.JSONDecoder()
# Leave room on the Python stack for recursive matching and discovery as well as parsing.
_MAX_NESTING = 128


class _Parser:
    """Read selections and delimiters from one string. Invalid syntax raises ValueError."""

    __slots__ = ("text", "position", "value_start")

    def __init__(self, text: str) -> None:
        self.text = text
        self.position = 0
        self.value_start = 0
        self._skip_space()

    def _skip_space(self) -> None:
        while self.position < len(self.text) and self.text[self.position].isspace():
            self.position += 1

    def fail(self, reason: str, *, at: int | None = None) -> Never:
        position = self.position if at is None else at
        line = self.text.count("\n", 0, position) + 1
        column = position - self.text.rfind("\n", 0, position)
        raise ValueError(f"selection at line {line}, column {column}: {reason}")

    def _take(self, token: str) -> bool:
        if not self.text.startswith(token, self.position):
            return False
        self.position += len(token)
        self._skip_space()
        return True

    def expect(self, token: str) -> None:
        if not self._take(token):
            self.fail(f"expected {token!r}")

    def expect_end(self) -> None:
        if self.position != len(self.text):
            self.fail("unexpected text after selection")

    def _read(self, pattern: re.Pattern[str], expected: str) -> str:
        match = pattern.match(self.text, self.position)
        if match is None:
            self.fail(f"expected {expected}")
        self.value_start = self.position
        self.position = match.end()
        self._skip_space()
        return match[0]

    def _quoted(self) -> str:
        if not self.text.startswith('"', self.position):
            self.fail("expected a double-quoted string")
        self.value_start = self.position
        try:
            value, self.position = _JSON.raw_decode(self.text, self.position)
        except json.JSONDecodeError as error:
            self.fail(error.msg, at=error.pos)
        self._skip_space()
        return str(value)

    def expression(self) -> SelectionExpression:
        """Read one selection, leaving the next token for the caller."""
        try:
            return self._expression(0)
        except pydantic.ValidationError as error:
            reason = error.errors()[0]["msg"].removeprefix("Value error, ")
            self.fail(reason, at=self.value_start)

    def _expression(self, depth: int) -> SelectionExpression:
        start = self.position
        first = self._atom(depth)
        result: SelectionExpression
        if self.text.startswith("-", self.position):
            if not (
                self.text[self.position - 1].isspace() and self.text[self.position + 1 : self.position + 2].isspace()
            ):
                self.fail("put whitespace on both sides of '-'")
            self.expect("-")
            exclude = self._atom(depth)
            self.value_start = start
            result = DifferenceSelection(include=first, exclude=exclude)
        elif self.text.startswith(("|", "&"), self.position):
            operator = self.text[self.position]
            operands = [first]
            while self._take(operator):
                operands.append(self._atom(depth))
            self.value_start = start
            if operator == "|":
                result = UnionSelection(alternatives=tuple(operands))
            else:
                result = IntersectionSelection(operands=tuple(operands))
        else:
            return first
        if self.text.startswith(("|", "&", "-"), self.position):
            self.fail("use parentheses to mix set operators or nest a difference")
        return result

    def _atom(self, depth: int) -> SelectionExpression:
        start = self.position
        if self.text.startswith("(", self.position):
            if depth == _MAX_NESTING:
                self.fail(f"at most {_MAX_NESTING} nested groups are allowed")
            self.expect("(")
            result = self._expression(depth + 1)
            self.expect(")")
            return result
        if self._take("["):
            self.expect("]")
            return UnionSelection(alternatives=())
        if self._take("*"):
            return self._selector(None, start)
        if self.text.startswith("@/", self.position):
            return self._path(self._read(_PATH, "a project path"))
        if self.text.startswith('"', self.position):
            name = self._quoted()
            if name.startswith("@/"):
                return self._path(name)
        else:
            name = self._read(_FILESET_TOKEN, "a selection such as a fileset name")
            if name in ("glob", "exact") and self._take("("):
                value = self._quoted()
                self.expect(")")
                if name == "glob":
                    return GlobSelection(pattern=value)
                return ExactPathSelection(path=self._identity(value))
        fileset = FilesetName.parse(name)
        if fileset.is_err():
            self.fail(fileset.unwrap_err()[0].format_message(), at=start)
        if self.text.startswith("[", self.position):
            return self._selector(fileset.unwrap(), start)
        return FilesetSelection(fileset=fileset.unwrap())

    def _identity(self, text: str) -> ProjectPathId:
        result = normalize_project_path_id(text)
        if result.is_err():
            self.fail(result.unwrap_err()[0].format_message(), at=self.value_start)
        return result.unwrap()

    def _path(self, text: str) -> ExactPathSelection | GlobSelection:
        path = self._identity(text)
        if _GLOB.search(path):
            return GlobSelection(pattern=path)
        return ExactPathSelection(path=path)

    def _selector(self, fileset: FilesetName | None, start: int) -> PropertySelection:
        self.expect("[")
        properties: dict[PropertyName, PropertyConstraint] = {}
        while True:
            parsed_name = PropertyName.parse(self._read(_PROPERTY_TOKEN, "a property name"))
            if parsed_name.is_err():
                self.fail(parsed_name.unwrap_err()[0].format_message(), at=self.value_start)
            name = parsed_name.unwrap()
            if name in properties:
                self.fail(f"duplicate property {name!r}", at=self.value_start)
            properties[name] = self._constraint()
            if not self._take(","):
                break
        self.expect("]")
        self.value_start = start
        return PropertySelection(fileset=fileset, properties=properties)

    def _constraint(self) -> PropertyConstraint:
        if self._take("in"):
            self.expect("[")
            choices = [self._literal()]
            while self._take(","):
                choices.append(self._literal())
            self.expect("]")
            return LiteralConstraint(values=frozenset(choices))
        self.expect("=")
        if self.text.startswith("$", self.position):
            variable = self._read(_VARIABLE, "a variable such as $M or $M?")[1:]
            return VariableConstraint(name=BindingName(variable.removesuffix("?")), optional=variable.endswith("?"))
        return LiteralConstraint(values=frozenset([self._literal()]))

    def _literal(self) -> PropertyValue | MissingValue:
        if self._take("missing"):
            return MISSING
        value = self._quoted()
        if not value:
            self.fail("use missing to match an absent property", at=self.value_start)
        if value.startswith("@/"):
            value = self._identity(value)
        return PropertyValue(value)


def parse_selection(text: str) -> SelectionExpression:
    """Validate one complete selection string for Pydantic."""
    parser = _Parser(text)
    result = parser.expression()
    parser.expect_end()
    return result


def parse_rule_expression(text: str) -> tuple[SelectionExpression, SelectionExpression]:
    """Validate a rule expression and return its source and target selections."""
    parser = _Parser(text)
    endpoint = "source"
    try:
        source = parser.expression()
        parser.expect("=>")
        endpoint = "target"
        target = parser.expression()
        if text.startswith("=>", parser.position):
            parser.fail("unexpected second '=>'")
        parser.expect_end()
    except ValueError as error:
        raise ValueError(f"rule `{text}` > {endpoint} {error}") from error
    return source, target


type _ExpressionText = Annotated[str, pydantic.StringConstraints(strict=True, strip_whitespace=False)]
type SelectionInput = Annotated[SelectionExpression, pydantic.ValidateAs(_ExpressionText, parse_selection)]
type RuleExpressionInput = Annotated[
    tuple[str, SelectionExpression, SelectionExpression],
    pydantic.ValidateAs(_ExpressionText, lambda text: (text, *parse_rule_expression(text))),
]
