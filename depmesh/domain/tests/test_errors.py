from __future__ import annotations

from depmesh.domain import errors


class TestInvalidIdentifierFormat:
    def test_as_record__identifies_the_field_and_preserves_input(self) -> None:
        error = errors.InvalidIdentifierFormat(id_type="relation ID", value="2_tests")

        record = error.as_record()
        assert record["code"] == "invalid_identifier_format"
        assert record["id_type"] == "relation ID"
        assert record["value"] == "2_tests"
        assert "Invalid relation ID '2_tests'" in error.format_message()
        assert "Start with an ASCII letter or underscore" in error.format_message()
        assert "ASCII letters, digits, underscores, dots or hyphens" in error.format_message()
