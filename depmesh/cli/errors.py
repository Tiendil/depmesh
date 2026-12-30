from depmesh.core import errors as core_errors


class EnvironmentError(core_errors.EnvironmentError):
    code: str = "cli_error"


class FileListReadFailed(EnvironmentError):
    code: str = "file_list_read_failed"
    message: str = "Could not read paths from standard input ({error.reason})."
    ways_to_fix: list[str] = ["Supply one UTF-8 path per line on standard input or use --fileset EXPR."]
    reason: str


class ReportReadFailed(EnvironmentError):
    code: str = "report_read_failed"
    message: str = "Could not read the report from standard input ({error.reason})."
    ways_to_fix: list[str] = ["Supply the report as UTF-8 text on standard input or pass it directly with --report."]
    reason: str
