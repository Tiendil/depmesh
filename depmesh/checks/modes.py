"""Resolve the checks that participate in a named mode."""

from collections.abc import Sequence

from llm_tool_cli.core.errors import EnvironmentErrors
from llm_tool_cli.core.result import Err, Ok, Result

from depmesh.checks import errors
from depmesh.checks.entities import DEFAULT_MODE_NAME, CheckDefinitions, CheckMode, CheckName, ModeName


def resolve_check_modes(
    checks: CheckDefinitions, mode: ModeName, check_names: Sequence[CheckName] = ()
) -> Result[dict[CheckName, CheckMode]]:
    """Resolve the mode for every eligible check or require it on each explicitly named check."""
    modes: dict[CheckName, CheckMode] = {}
    problems: EnvironmentErrors = []
    requested = dict.fromkeys(check_names)
    for name in requested or checks:
        check = checks.get(name)
        if check is None:
            problems.append(errors.UnknownCheck(check=name))
            continue

        resolved = check.resolve_mode(mode)
        if resolved is not None:
            modes[name] = resolved
        elif requested:
            problems.append(errors.MissingCheckMode(check=name, mode=mode))

    if problems:
        return Err(problems)
    if not modes and mode != DEFAULT_MODE_NAME:
        return Err([errors.UnknownMode(mode=mode)])
    return Ok(modes)
