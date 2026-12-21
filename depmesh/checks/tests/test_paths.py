from __future__ import annotations

import pytest

from depmesh.checks import errors, parse_selected_paths


class TestParseSelectedPaths:
    def test_empty_input_selects_no_files(self) -> None:
        assert parse_selected_paths(b"").unwrap() == frozenset()

    @pytest.mark.parametrize("data", [b"a\nb", b"a\nb\n", b"a\r\nb\r\n", b"a\r\nb\n"])
    def test_accepts_lf_and_crlf_with_optional_final_line_ending(self, data: bytes) -> None:
        assert parse_selected_paths(data).unwrap() == {"@/a", "@/b"}

    def test_normalizes_and_deduplicates_relative_and_root_anchored_paths(self) -> None:
        data = b"src//./app.py\n@/src/lib/../app.py\n@/docs//guide.md\n.\n@/"

        assert parse_selected_paths(data).unwrap() == {"@/src/app.py", "@/docs/guide.md", "@/"}

    @pytest.mark.parametrize("path", ["  ", " \tété à Paris.md ", "@name/file", "~/file", '"a b"', r"a\b"])
    def test_preserves_literal_path_text(self, path: str) -> None:
        assert parse_selected_paths(path.encode()).unwrap() == {f"@/{path}"}

    def test_reports_invalid_utf8_on_its_line(self) -> None:
        (error,) = parse_selected_paths(b"file\r\n@/file\nbad\xff\n").unwrap_err()

        assert isinstance(error, errors.InvalidPathEncoding)
        assert error.line == 3
        assert isinstance(error.cause, UnicodeDecodeError)
        assert "cause" not in error.as_record()

    @pytest.mark.parametrize("path", ["", "a\x00b", "a\rb", "/file", "../file", "@/dir/../../file", "dir/"])
    def test_rejects_the_whole_input_and_preserves_the_invalid_path(self, path: str) -> None:
        data = f"valid\r\n{path}\nother".encode()

        assert parse_selected_paths(data).unwrap_err() == [errors.InvalidSelectedPath(line=2, path=path)]

    @pytest.mark.parametrize(
        ("data", "line", "path"),
        [(b"\n", 1, ""), (b"file\n\n", 2, ""), (b"file\r", 1, "file\r"), (b"../x\n\xff", 1, "../x")],
    )
    def test_reports_the_first_invalid_line(self, data: bytes, line: int, path: str) -> None:
        assert parse_selected_paths(data).unwrap_err() == [errors.InvalidSelectedPath(line=line, path=path)]
