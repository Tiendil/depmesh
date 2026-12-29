from llm_tool_cli.core.context import ContextValue

from depmesh.checks.entities import CheckContext
from depmesh.checks.processors import BUILTIN_PROCESSORS, processor_module_name
from depmesh.checks.validation import validate_checks

record_context = ContextValue[CheckContext]("record_context")

__all__ = [
    "BUILTIN_PROCESSORS",
    "processor_module_name",
    "record_context",
    "validate_checks",
]
