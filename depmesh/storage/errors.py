from pathlib import Path

from depmesh.core import errors as core_errors


class EnvironmentError(core_errors.EnvironmentError):
    code: str = "storage_error"


class CheckDatabaseError(EnvironmentError):
    code: str = "check_database_error"
    message: str = "Cannot use the check database at {error.path} ({error.reason})."
    ways_to_fix: list[str] = ["Check the cache location and permissions or select another cache with --cache-dir."]
    path: Path
    reason: str
