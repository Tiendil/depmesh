from llm_tool_cli.subprocesses import CommandArguments

from depmesh.filesets.selections.base import FilesetDescriptor, SourceSelection
from depmesh.filesets.sources import SourceResult, load_command_paths, parse_selected_paths


class CommandSelection(SourceSelection):
    """Read one project path per line from a configured command."""

    command: CommandArguments

    def load_paths(self) -> SourceResult:
        return load_command_paths(self.command, parse_selected_paths)


class CommandInput(FilesetDescriptor):
    command: CommandArguments

    def selection(self) -> CommandSelection:
        return CommandSelection(command=self.command)
