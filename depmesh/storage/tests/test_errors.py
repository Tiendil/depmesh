from pathlib import Path

from depmesh.storage.errors import CheckDatabaseError


class TestCheckDatabaseError:
    def test_format_message__identifies_database_and_reason(self) -> None:
        path = Path("/cache/db.sqlite3")
        error = CheckDatabaseError(path=path, reason="missing table")

        assert error.code == "check_database_error"
        assert str(path) in error.format_message()
        assert "missing table" in error.format_message()
