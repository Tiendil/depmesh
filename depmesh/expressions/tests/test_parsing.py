from __future__ import annotations

import pydantic
import pytest

from depmesh.expressions import RuleExpressionInput, SelectionInput
from depmesh.expressions.parsing import _Parser, parse_rule_expression, parse_selection
from depmesh.filesets import SelectionExpression
from depmesh.filesets.entities import MISSING
from depmesh.filesets.tests import make


class TestSelectionInput:
    @pytest.mark.parametrize("value", [b"docs", True, 12, None, ["docs"], {"glob": "@/src/*.py"}])
    def test_validate_python__requires_string(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(SelectionInput).validate_python(value)


class TestRuleExpressionInput:
    def test_validate_python__preserves_expression_with_source_and_target(self) -> None:
        text = '  "docs"\n    =>    guides  '
        assert pydantic.TypeAdapter(RuleExpressionInput).validate_python(text) == (
            text,
            make.reference("docs"),
            make.reference("guides"),
        )

    @pytest.mark.parametrize(
        "value",
        [
            b"a => b",
            True,
            12,
            None,
            ["a", "b"],
            {"source": "a", "target": "b"},
            (make.reference("a"), make.reference("b")),
        ],
    )
    def test_validate_python__requires_string(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(RuleExpressionInput).validate_python(value)

    @pytest.mark.parametrize(
        ("text", "endpoint", "location"),
        [
            ("\n    ) => b", "source", "line 2, column 5"),
            ("\n  a =>   ", "target", "line 2, column 10"),
        ],
    )
    def test_validate_python__preserves_positions_in_untrimmed_text(
        self, text: str, endpoint: str, location: str
    ) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            pydantic.TypeAdapter(RuleExpressionInput).validate_python(text)

        (error,) = caught.value.errors()
        assert f"rule `{text}` > {endpoint} selection at {location}" in error["msg"]


class TestParseSelection:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("docs", make.reference("docs")),
            ("glob", make.reference("glob")),
            ("exact", make.reference("exact")),
            ("  spec.Doc-1 \n", make.reference("spec.Doc-1")),
            ('"spec.Doc-1"', make.reference("spec.Doc-1")),
            (r'"_docs\u002eold\u002d"', make.reference("_docs.old-")),
            ('"@/docs/notes (1).md "', make.exact("@/docs/notes (1).md ")),
            ("@/docs/./misc/../note-1.md", make.exact("@/docs/note-1.md")),
            ("@/src/*.py", make.glob("@/src/*.py")),
            ("@/tmp*/../readme.md", make.exact("@/readme.md")),
            ("@/src/[() |&].py", make.glob("@/src/[() |&].py")),
            ("@/src/[]a].py", make.glob("@/src/[]a].py")),
            ("@/src/[!]].py", make.glob("@/src/[!]].py")),
            ("@/src/[a/b].py", make.exact("@/src/[a/b].py")),
            ("@/src/**/*.py", make.glob("@/src/**/*.py")),
            ("@/src/?.py", make.glob("@/src/?.py")),
            ("@/src/[a-z].py", make.glob("@/src/[a-z].py")),
            ("@/src/[*].py", make.glob("@/src/[*].py")),
            ("@/src/[.py", make.exact("@/src/[.py")),
            ("@/src/{**pkg}/test_{*name}.py", make.glob("@/src/{**pkg}/test_{*name}.py")),
            ('"@/src with spaces/?.py"', make.glob("@/src with spaces/?.py")),
            ('exact("@/dir/../[a]*?.py")', make.exact("@/[a]*?.py")),
            ('glob("@/README.md")', make.glob("@/README.md")),
            ('glob("docs/read me/*.md")', make.glob("@/docs/read me/*.md")),
            ("[]", make.union()),
        ],
    )
    def test_atoms(self, text: str, expected: SelectionExpression) -> None:
        assert parse_selection(text) == expected

    def test_scoped_bindings_and_literals(self) -> None:
        result = parse_selection(
            '"some.files-1"[identity=$P, module=$M?, kind in ["module", "cli", missing], label="$M"]'
        )
        assert result == make.select(
            "some.files-1",
            identity=make.variable("P"),
            module=make.variable("M", optional=True),
            kind=make.literal("module", "cli", MISSING),
            label=make.literal("$M"),
        )

    def test_catalog_selector(self) -> None:
        assert parse_selection("*[named_for=$P]") == make.select(None, named_for=make.variable("P"))

    def test_property_names_preserve_case(self) -> None:
        assert parse_selection('docs[File_kind2=$K, file_kind2=$k, Identity="custom"]') == make.select(
            "docs",
            File_kind2=make.variable("K"),
            file_kind2=make.variable("k"),
            Identity=make.literal("custom"),
        )

    def test_absence_and_a_literal_named_missing(self) -> None:
        assert parse_selection('docs[module=missing, label="missing"]') == make.select(
            "docs", module=make.literal(MISSING), label=make.literal("missing")
        )

    def test_property_path_literals_are_normalized(self) -> None:
        assert parse_selection('docs[ref="@/src/../file", links in ["@//file", "@/./other"]]') == make.select(
            "docs", ref=make.literal("@/file"), links=make.literal("@/file", "@/other")
        )

    def test_json_escapes_and_syntax_in_literals(self) -> None:
        assert parse_selection(r'files[label=" \"line\n\\x\" | = => ] "]') == make.select(
            "files", label=make.literal(' "line\n\\x" | = => ] ')
        )

    @pytest.mark.parametrize(
        "text",
        [
            "",
            " ",
            "()",
            "(a | b",
            "a)",
            "a b",
            "a => b",
            "a=>b",
            "a -> b",
            "a |",
            "a - b - c",
            "(a)- b",
            "a -(b)",
            "-docs",
            "a | b & c",
            "a & b - c",
            "a - b | c",
            "(a | b) [label=$A]",
            '""',
            '"unterminated',
            r'"invalid\q"',
            'glob("@/missing"',
            "glob(@/a.py)",
            'exact("relative/path")',
            'unknown("@/a.py")',
            "@/src/{*bad-name}",
            "@/src/{*bad.name}",
            "@/../outside",
            "*",
            "*[]",
            "docs[]",
            "docs[kind=$A, kind=$B]",
            "docs[kind=$1]",
            "docs[kind=$bad.name]",
            "docs[kind=$bad-name]",
            "docs[kind=$]",
            "docs[kind=$ M]",
            "docs[kind=$M??]",
            "docs[kind=$M,]",
            "docs[kind=$M other=$K]",
            "docs[kind=bare]",
            'docs[kind=""]',
            "docs[kind in []]",
            "docs[kind in [$M]]",
            'docs[kind in ["x", ""]]',
            'docs[kind in ["x", "y"]',
            'docs[identity="literal"]',
            'docs[ref="@/../outside"]',
        ],
    )
    def test_malformed_input(self, text: str) -> None:
        with pytest.raises(pydantic.ValidationError):
            pydantic.TypeAdapter(SelectionInput).validate_python(text)

    @pytest.mark.parametrize("operand", [")", '""', "@/src/{*bad-name}"])
    def test_syntax_error_position_in_multiline_input(self, operand: str) -> None:
        with pytest.raises(pydantic.ValidationError, match="line 2, column 4"):
            pydantic.TypeAdapter(SelectionInput).validate_python(f"docs |\n   {operand}")

    @pytest.mark.parametrize(
        ("text", "reason"),
        [
            ("docs & (a | a | b)", "duplicate union operands"),
            ('other | docs[identity="bad", kind=$K]', "`identity` must use a variable constraint"),
        ],
    )
    def test_model_error_reports_start_of_invalid_selection(self, text: str, reason: str) -> None:
        with pytest.raises(pydantic.ValidationError, match=f"line 1, column 9: {reason}"):
            pydantic.TypeAdapter(SelectionInput).validate_python(text)

    @pytest.mark.parametrize(
        ("operand", "name"),
        [
            ("2_docs", "2_docs"),
            (".docs[kind=$K]", ".docs"),
            ("docsΔ", "docsΔ"),
            ('"-docs"', "-docs"),
            ('" name | another "', " name | another "),
            ('"some files"[kind=$K]', "some files"),
            ('"*"', "*"),
            (r'"docs\u0020old"', "docs old"),
        ],
    )
    def test_invalid_fileset_reports_decoded_name_and_start_position(self, operand: str, name: str) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            pydantic.TypeAdapter(SelectionInput).validate_python(f"other |\n  {operand}")

        (error,) = caught.value.errors()
        assert f"line 2, column 3: Invalid FilesetName {name!r}" in error["msg"]

    @pytest.mark.parametrize("name", ["2_kind", "file:kind", "file.kind", "file-kind"])
    def test_invalid_property_reports_full_name_and_start_position(self, name: str) -> None:
        with pytest.raises(pydantic.ValidationError) as caught:
            pydantic.TypeAdapter(SelectionInput).validate_python(f'docs[label="x",\n  {name}="y"]')

        (error,) = caught.value.errors()
        assert f"line 2, column 3: Invalid PropertyName {name!r}" in error["msg"]

    def test_duplicated_property_reports_second_name_position(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="line 1, column 16"):
            pydantic.TypeAdapter(SelectionInput).validate_python('docs[kind="x", kind="y"]')

    def test_invalid_exact_path_reports_opening_quote_position(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="line 1, column 7"):
            pydantic.TypeAdapter(SelectionInput).validate_python('exact("invalid")')

    def test_maximum_nesting(self) -> None:
        assert parse_selection("(" * 128 + "docs" + ")" * 128) == make.reference("docs")

    def test_excessive_nesting_reports_a_validation_error(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="line 1, column 129"):
            pydantic.TypeAdapter(SelectionInput).validate_python("(" * 129 + "docs" + ")" * 129)


class TestParseRuleExpression:
    @pytest.mark.parametrize("text", ["a=>b", "a => b", "  a\n =>\n  b\t"])
    def test_arrow_separates_source_and_target(self, text: str) -> None:
        assert parse_rule_expression(text) == (make.reference("a"), make.reference("b"))

    def test_set_operations_stay_on_their_own_side(self) -> None:
        assert parse_rule_expression("(a | b) - c => d & e") == (
            make.difference(make.union(make.reference("a"), make.reference("b")), make.reference("c")),
            make.intersection(make.reference("d"), make.reference("e")),
        )

    def test_empty_union_is_a_selection(self) -> None:
        assert parse_rule_expression("[]=>[]") == (make.union(), make.union())

    def test_quoted_filesets_next_to_arrow(self) -> None:
        assert parse_rule_expression(r'"a-b"=>"c.d"') == (
            make.reference("a-b"),
            make.reference("c.d"),
        )

    def test_arrows_inside_literal_constraints(self) -> None:
        assert parse_rule_expression(r'a[kind="x=>y"] => *[kind in ["\"=>", "=>"]]') == (
            make.select("a", kind=make.literal("x=>y")),
            make.select(None, kind=make.literal('"=>', "=>")),
        )

    @pytest.mark.parametrize(
        ("text", "column"),
        [
            ("a", 2),
            ("a = > b", 3),
            ('"a-b"', 6),
            ('a[kind="=>"]', 13),
            ("a=>b=>c", 5),
            ("a => b => c", 8),
        ],
    )
    def test_requires_exactly_one_arrow(self, text: str, column: int) -> None:
        with pytest.raises(ValueError) as caught:
            parse_rule_expression(text)

        assert "=>" in str(caught.value).removeprefix(f"rule `{text}` > ")
        assert f"line 1, column {column}:" in str(caught.value)

    @pytest.mark.parametrize(
        ("text", "endpoint", "location"),
        [
            ("", "source", "line 1, column 1"),
            (" => b", "source", "line 1, column 2"),
            ("a => ", "target", "line 1, column 6"),
            ("a => => b", "target", "line 1, column 6"),
            ("(a => b) => c", "source", "line 1, column 4"),
            ("a => (b => c)", "target", "line 1, column 9"),
            ("a => b c", "target", "line 1, column 8"),
            ("a =>\n  b & )", "target", "line 2, column 7"),
            ("a => b | b", "target", "line 1, column 6"),
            ('"a=>b" => b', "source", "line 1, column 1"),
            ('a =>\n  "2.Δ"', "target", "line 2, column 3"),
        ],
    )
    def test_endpoint_error_in_full_expression(self, text: str, endpoint: str, location: str) -> None:
        with pytest.raises(ValueError) as caught:
            parse_rule_expression(text)

        assert f"rule `{text}` > {endpoint} selection at {location}" in str(caught.value)


class TestParser:
    def test_expression__reads_one_selection_at_a_time(self) -> None:
        parser = _Parser("  docs | notes =>\n  guides  ")

        assert parser.expression() == make.union(make.reference("docs"), make.reference("notes"))
        parser.expect("=>")
        assert parser.expression() == make.reference("guides")
        parser.expect_end()

    def test_expect__reports_missing_token_position(self) -> None:
        parser = _Parser("docs\n  guides")
        parser.expression()

        with pytest.raises(ValueError, match="line 2, column 3"):
            parser.expect("=>")

    def test_expect_end__rejects_trailing_input(self) -> None:
        parser = _Parser("docs=>guides")
        parser.expression()

        with pytest.raises(ValueError, match="line 1, column 5"):
            parser.expect_end()

    def test_expression__union_with_three_operands_has_one_group(self) -> None:
        assert _Parser("a | b | c").expression() == make.union(
            make.reference("a"), make.reference("b"), make.reference("c")
        )

    def test_expression__intersection_with_three_operands_has_one_group(self) -> None:
        assert _Parser("a & b & c").expression() == make.intersection(
            make.reference("a"), make.reference("b"), make.reference("c")
        )

    def test_expression__parentheses_preserve_nested_union(self) -> None:
        assert _Parser("a|(b|c)").expression() == make.union(
            make.reference("a"), make.union(make.reference("b"), make.reference("c"))
        )

    def test_expression__parenthesized_difference(self) -> None:
        assert _Parser("(a - b) - c").expression() == make.difference(
            make.difference(make.reference("a"), make.reference("b")), make.reference("c")
        )

    def test_expression__nested_multiline_operations(self) -> None:
        result = _Parser("""
            (python - (tests | @/src/**/migrations/*.py))
            | (frontend & @/site/*.ts)
            """).expression()
        assert result == make.union(
            make.difference(
                make.reference("python"), make.union(make.reference("tests"), make.glob("@/src/**/migrations/*.py"))
            ),
            make.intersection(make.reference("frontend"), make.glob("@/site/*.ts")),
        )
