from pathlib import Path

from depmesh.storage.errors import TaskDatabaseError


class TestTaskDatabaseError:
    def test_format_message__identifies_database_and_reason(self) -> None:
        path = Path("/cache/db.sqlite3")
        error = TaskDatabaseError(path=path, reason="missing table")

        assert error.code == "task_database_error"
        assert "task database" in error.format_message()
        assert str(path) in error.format_message()
        assert "missing table" in error.format_message()
