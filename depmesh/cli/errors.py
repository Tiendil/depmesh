from depmesh.core import errors as core_errors


class EnvironmentError(core_errors.EnvironmentError):
    code: str = "cli_error"


class FileListReadFailed(EnvironmentError):
    code: str = "file_list_read_failed"
    message: str = "Could not read paths from standard input ({error.reason})."
    ways_to_fix: list[str] = ["Supply UTF-8 paths on standard input or pass the paths as arguments."]
    reason: str


class ReportReadFailed(EnvironmentError):
    code: str = "report_read_failed"
    message: str = "Could not read the report from standard input ({error.reason})."
    ways_to_fix: list[str] = ["Supply the report as UTF-8 text on standard input or pass it directly with --report."]
    reason: str
