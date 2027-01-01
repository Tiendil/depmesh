from __future__ import annotations

import json
import shlex
from collections import Counter
from collections.abc import Mapping
from typing import ClassVar, Literal

import pydantic
from llm_tool_cli.paths import CacheRootPath, ProjectConfigPath, ProjectPathId
from llm_tool_cli.protocol.logic_cells import ContentCell
from llm_tool_cli.protocol.logic_cells.base import LogicCell
from llm_tool_cli.protocol.output_cells import AutomationOutputCell, HumanOutputCell, LLMOutputCell
from llm_tool_cli.protocol.output_cells.base import OutputCell

from depmesh.discovery.entities import QueryResult, Relation
from depmesh.domain.entities import FileState, RelationDescription, RelationDirection, RelationId
from depmesh.filesets import PropertyDefinitions
from depmesh.filesets.entities import FilesetName, ResolvedProperties
from depmesh.policies.entities import (
    ActionRequest,
    ActionRequestId,
    CheckedTaskId,
    PolicyDefinition,
    PolicyName,
    TaskContext,
    TaskCount,
    TaskDetails,
    TaskField,
    TaskStatus,
)
from depmesh.processing.entities import ProcessingResult

_MISSING_SUFFIX = " (missing)"
_PROPERTY_SEPARATOR = "  "


class DependenciesCell(LogicCell):
    is_journal: Literal[False] = pydantic.Field(default=False, exclude=True)
    result: QueryResult
    directions: tuple[RelationDirection, ...]

    def render_human(self) -> list[OutputCell]:
        return self._render_text(HumanOutputCell)

    def render_llm(self) -> list[OutputCell]:
        return self._render_text(LLMOutputCell)

    def _render_text(self, cell_type: type[OutputCell]) -> list[OutputCell]:
        cells: list[OutputCell] = []
        descriptions = {direction.id: direction.description for direction in self.directions}

        for relation_id, dependencies in self.result.grouped_by_relation_id().items():
            description = descriptions.get(relation_id)
            lines = [description, ""] if description is not None else []
            lines.extend(
                f"- {_display_file(dependency.artifact, dependency.state, separator=None)}"
                for dependency in dependencies
            )
            cells.append(
                cell_type.build_markdown(
                    kind="dependencies", content="\n".join(lines), type="dependencies", relation=relation_id
                )
            )

        return cells

    def render_automation(self) -> list[OutputCell]:
        return [
            AutomationOutputCell.build_meta(
                kind="dependency",
                type="dependency",
                relation=dependency.relation,
                dependency=dependency.artifact,
                state=dependency.state.value,
            )
            for dependency in self.result.dependencies
        ]


class RelationsCell(LogicCell):
    """Keep the two directions of each relation together in every protocol."""

    is_journal: Literal[False] = pydantic.Field(default=False, exclude=True)
    relations: tuple[Relation, ...]

    def render_human(self) -> list[OutputCell]:
        return self._render_text(HumanOutputCell)

    def render_llm(self) -> list[OutputCell]:
        return self._render_text(LLMOutputCell)

    def _render_text(self, cell_type: type[OutputCell]) -> list[OutputCell]:
        if not self.relations:
            return []
        width = max(len("Canonical"), max(len(relation.id) for relation in self.relations))
        lines = [f"{'Canonical':<{width}}  Reverse"]
        lines.extend(f"{relation.id:<{width}}  {relation.reverse_id}" for relation in self.relations)
        for relation in self.relations:
            descriptions = [
                f"{name} — {_display_detail(description)}"
                for name, description in (
                    (relation.id, relation.description),
                    (relation.reverse_id, relation.reverse_description),
                )
                if description is not None
            ]
            if descriptions:
                lines.extend(["", *descriptions])
        return [cell_type.build_markdown(kind="relations", type="relations", content="\n".join(lines))]

    def render_automation(self) -> list[OutputCell]:
        return [
            AutomationOutputCell.build_meta(
                kind="relation",
                type="relation",
                relation=relation.id,
                reverse_id=relation.reverse_id,
                description=relation.description,
                reverse_description=relation.reverse_description,
            )
            for relation in self.relations
        ]


class PolicyCell(LogicCell):
    """Describe processor transitions without exposing commands, prompts or other processor settings."""

    is_journal: Literal[False] = pydantic.Field(default=False, exclude=True)
    name: PolicyName
    definition: PolicyDefinition

    def render_human(self) -> list[OutputCell]:
        return self._render_text(HumanOutputCell)

    def render_llm(self) -> list[OutputCell]:
        return self._render_text(LLMOutputCell)

    def _render_text(self, cell_type: type[OutputCell]) -> list[OutputCell]:
        policy = self.definition
        lines = [_display_detail(policy.description), ""] if policy.description is not None else []
        lines.extend(
            [
                f"Relation       {policy.relation}",
                f"Fileset        {policy.files or 'all files'}",
                f"Match          {policy.match.value}",
                f"Statuses       {_display_status_names(policy.statuses)}",
                f"Prerequisites  {', '.join(policy.prerequisites) or '(none)'}",
                "",
                "Processors",
            ]
        )
        for name, processor in policy.processors.items():
            inputs = _display_status_names(processor.input)
            outputs = _display_status_names(processor.output)
            lines.append(f"- {name} ({processor.kind})  {inputs} → {outputs}")
        return [cell_type.build_markdown(kind="policy", type="policy", policy=self.name, content="\n".join(lines))]

    def render_automation(self) -> list[OutputCell]:
        policy = self.definition
        return [
            AutomationOutputCell(
                kind="policy",
                media_type=None,
                content=None,
                record={
                    "type": "policy",
                    "policy": self.name,
                    "description": policy.description,
                    "relation": policy.relation,
                    "files": policy.files,
                    "match": policy.match.value,
                    "statuses": list(policy.statuses),
                    "prerequisites": list(policy.prerequisites),
                    "processors": [
                        {
                            "name": name,
                            "kind": processor.kind,
                            "input": list(processor.input),
                            "output": list(processor.output),
                        }
                        for name, processor in policy.processors.items()
                    ],
                },
            )
        ]


def _display_status_names(statuses: tuple[TaskStatus, ...]) -> str:
    """Quote names that could be mistaken for separators or other parts of a transition."""
    return ", ".join(status if status.isidentifier() else json.dumps(status) for status in statuses)


def fileset_cell(fileset: FilesetName, properties: PropertyDefinitions) -> ContentCell:
    templates = [f"{name}={value}" for name, value in sorted(properties.items())]
    return ContentCell(
        kind="fileset",
        meta={"type": "fileset", "fileset": fileset, "properties": templates},
    )


class FilesetMembersCell(LogicCell):
    is_journal: Literal[False] = pydantic.Field(default=False, exclude=True)
    fileset: FilesetName | None
    members: Mapping[ProjectPathId, tuple[FileState, ResolvedProperties]]

    def render_human(self) -> list[OutputCell]:
        return self._render_text(HumanOutputCell)

    def render_llm(self) -> list[OutputCell]:
        return self._render_text(LLMOutputCell)

    def _render_text(self, cell_type: type[OutputCell]) -> list[OutputCell]:
        if not self.members:
            return []
        lines = []
        for path, (state, properties) in self.members.items():
            lines.append(_display_properties(_display_file(path, state, separator=_PROPERTY_SEPARATOR), properties))
        return [
            cell_type.build_markdown(
                kind="fileset_members",
                type="fileset_members",
                content="\n".join(lines),
                **({"fileset": self.fileset} if self.fileset is not None else {}),
            )
        ]

    def render_automation(self) -> list[OutputCell]:
        return [
            AutomationOutputCell(
                kind="fileset_member",
                media_type=None,
                content=None,
                record={
                    "type": "fileset_member",
                    "fileset": self.fileset,
                    "artifact": path,
                    "state": state.value,
                    "properties": {name: value for name, value in properties.items()},
                },
            )
            for path, (state, properties) in self.members.items()
        ]


class FilesetMembershipsCell(LogicCell):
    _kind: ClassVar[str] = "fileset_memberships"

    is_journal: Literal[False] = pydantic.Field(default=False, exclude=True)
    artifact: ProjectPathId
    state: FileState
    memberships: Mapping[FilesetName, ResolvedProperties]

    def render_human(self) -> list[OutputCell]:
        return self._render_text(HumanOutputCell)

    def render_llm(self) -> list[OutputCell]:
        return self._render_text(LLMOutputCell)

    def _render_text(self, cell_type: type[OutputCell]) -> list[OutputCell]:
        content = "\n".join(
            _display_properties(name, properties) for name, properties in sorted(self.memberships.items())
        )
        return [
            cell_type.build_markdown(
                kind=self._kind,
                content=content,
                type=self._kind,
                artifact=_display_name(self.artifact, separator=None),
                state=self.state.value,
            )
        ]

    def render_automation(self) -> list[OutputCell]:
        return [
            AutomationOutputCell(
                kind=self._kind,
                media_type=None,
                content=None,
                record={"type": self._kind, **self.model_dump(mode="json")},
            )
        ]


class TaskSummaryCell(LogicCell):
    _kind: ClassVar[str] = "task_summary"

    is_journal: Literal[False] = pydantic.Field(default=False, exclude=True)
    statuses_by_policy: Mapping[PolicyName, Mapping[TaskStatus, int]]

    @property
    def totals(self) -> Counter[TaskStatus]:
        totals: Counter[TaskStatus] = Counter()
        for counts in self.statuses_by_policy.values():
            totals.update(counts)
        return totals

    @property
    def _statistics(self) -> dict[str, int]:
        """Only scans report additional statistics after the totals."""
        return {}

    def render_human(self) -> list[OutputCell]:
        return self._render_text(HumanOutputCell)

    def render_llm(self) -> list[OutputCell]:
        return self._render_text(LLMOutputCell)

    def _render_text(self, cell_type: type[OutputCell]) -> list[OutputCell]:
        totals = self.totals
        rows: list[tuple[str, str | int, str]] = [
            ("Policy", "Tasks", "Statuses"),
            *(
                (name, sum(counts.values()), _display_statuses(counts))
                for name, counts in self.statuses_by_policy.items()
            ),
            ("", "", ""),
            ("Total", totals.total(), _display_statuses(totals)),
            *((name.replace("_", " ").capitalize(), value, "") for name, value in self._statistics.items()),
        ]
        name_width = max(len(name) for name, _, _ in rows)
        count_width = max(len(str(count)) for _, count, _ in rows)
        lines = [
            f"{name:<{name_width}}  {count:>{count_width}}  {statuses}".rstrip() for name, count, statuses in rows
        ]
        return [cell_type.build_markdown(kind=self._kind, type=self._kind, content="\n".join(lines))]

    def render_automation(self) -> list[OutputCell]:
        totals = self.totals
        return [
            AutomationOutputCell(
                kind=self._kind,
                media_type=None,
                content=None,
                record={
                    "type": self._kind,
                    "policies": [
                        {
                            "policy": name,
                            "tasks": sum(counts.values()),
                            "statuses": {status: count for status, count in counts.items()},
                        }
                        for name, counts in self.statuses_by_policy.items()
                    ],
                    "tasks": totals.total(),
                    "statuses": {status: count for status, count in totals.items()},
                    **self._statistics,
                },
            )
        ]


class TaskScanCell(TaskSummaryCell):
    _kind: ClassVar[str] = "task_scan"

    files_examined: int
    tasks_created: int
    tasks_removed: int

    @property
    def _statistics(self) -> dict[str, int]:
        return {
            "files_examined": self.files_examined,
            "tasks_created": self.tasks_created,
            "tasks_removed": self.tasks_removed,
        }


class TaskProcessCell(LogicCell):
    _kind: ClassVar[str] = "task_process"

    is_journal: Literal[False] = pydantic.Field(default=False, exclude=True)
    result: ProcessingResult

    def render_human(self) -> list[OutputCell]:
        return self._render_text(HumanOutputCell)

    def render_llm(self) -> list[OutputCell]:
        return self._render_text(LLMOutputCell)

    def _render_text(self, cell_type: type[OutputCell]) -> list[OutputCell]:
        lines = [
            f"Tasks processed    {self.result.tasks_processed}",
            f"Dispatches         {self.result.dispatches}",
            f"Batches            {self.result.batches}",
            f"Frontier size      {self.result.frontier_size}",
        ]
        return [cell_type.build_markdown(kind=self._kind, type=self._kind, content="\n".join(lines))]

    def render_automation(self) -> list[OutputCell]:
        return [
            AutomationOutputCell(
                kind=self._kind,
                media_type=None,
                content=None,
                record={
                    "type": self._kind,
                    **self.result.model_dump(mode="json", exclude={"action_request", "unresolved"}),
                },
            )
        ]


class ActionRequestCell(LogicCell):
    _kind: ClassVar[str] = "action_request"

    is_journal: Literal[False] = pydantic.Field(default=False, exclude=True)
    action_request_id: ActionRequestId
    request: ActionRequest
    config_path: ProjectConfigPath
    cache_dir: CacheRootPath

    def render_human(self) -> list[OutputCell]:
        return self._render_text(HumanOutputCell, ["depmesh"])

    def render_llm(self) -> list[OutputCell]:
        return self._render_text(LLMOutputCell, ["depmesh", "-p", "llm"])

    def _render_text(self, cell_type: type[OutputCell], command: list[str]) -> list[OutputCell]:
        request = self.request
        prefix = [
            *command,
            "--config",
            str(self.config_path),
            "--cache-dir",
            str(self.cache_dir),
            "complete-action-request",
            self.action_request_id,
        ]
        text = "".join(
            char if char.isprintable() or char == "\n" else ascii(char)[1:-1]
            for char in request.text.replace("\r\n", "\n")
        )
        lines = [
            text,
            "",
            "## Complete the action request",
            "",
            "To record a decision, choose one command.",
            "Processing continues automatically with the original options and fresh limits.",
            "To stop after saving the decision, add `--no-continue` before the ID.",
            'For a status other than `pending`, add `--report "reason"` before the ID to replace the report.',
            "",
            "```bash",
        ]
        for status in request.transitions:
            args = ["--", status] if status.startswith("-") else [status]
            lines.append(" ".join(_bash_argument(value) for value in [*prefix, *args]))
        lines.append("```")
        return [
            cell_type.build_markdown(
                kind=self._kind, type=self._kind, action_request_id=self.action_request_id, content="\n".join(lines)
            )
        ]

    def render_automation(self) -> list[OutputCell]:
        return [
            AutomationOutputCell.build_markdown(
                kind=self._kind,
                type=self._kind,
                action_request_id=self.action_request_id,
                content=self.request.text,
                transitions=list(self.request.transitions),
            )
        ]


def _bash_argument(value: str) -> str:
    """Keep commands on one line and let Bash restore any control characters."""
    if value.isprintable():
        return shlex.quote(value)
    escaped = "".join(
        char if char.isprintable() and char not in "'\\" else "".join(f"\\x{byte:02x}" for byte in char.encode())
        for char in value
    )
    return f"$'{escaped}'"


def task_mark_cell(tasks_changed: TaskCount) -> ContentCell:
    return ContentCell(kind="task_mark", meta={"type": "task_mark", "tasks_changed": tasks_changed})


def task_delete_cell(tasks_removed: TaskCount) -> ContentCell:
    return ContentCell(kind="task_delete", meta={"type": "task_delete", "tasks_removed": tasks_removed})


class TasksCell(LogicCell):
    _kind: ClassVar[str] = "tasks"

    is_journal: Literal[False] = pydantic.Field(default=False, exclude=True)
    tasks: tuple[TaskDetails, ...]
    policies: Mapping[PolicyName, TaskContext]
    fields: tuple[TaskField, ...] | None

    def render_human(self) -> list[OutputCell]:
        return self._render_text(HumanOutputCell)

    def render_llm(self) -> list[OutputCell]:
        return self._render_text(LLMOutputCell)

    def _render_text(self, cell_type: type[OutputCell]) -> list[OutputCell]:
        if not self.tasks:
            return []

        separator = "  "
        header: tuple[str, ...]
        rows: list[tuple[str, ...]]
        if self.fields is None:
            lines = [*self._descriptions(), ""]
            header = ("ID", "Status", "Policy", "Source", "Target")
            rows = [
                (
                    CheckedTaskId.build(task.task_id),
                    _display_name(task.status, separator=separator),
                    task.policy,
                    _display_file(task.source, task.source_state, separator=separator),
                    _display_file(task.target, task.target_state, separator=separator),
                )
                for task in self.tasks
            ]
        else:
            lines = []
            header = tuple(field.value for field in self.fields)
            rows = [
                tuple(_display_task_value(self._field_value(task, field), separator) for field in self.fields)
                for task in self.tasks
            ]
        # Limit padding so one long value cannot widen every row. Never truncate values.
        widths = [min(40, max(map(len, column))) for column in zip(header, *rows, strict=True)]

        def display_row(row: tuple[str, ...]) -> str:
            return separator.join(value.ljust(width) for value, width in zip(row, widths, strict=True)).rstrip()

        lines.append(display_row(header))
        for task, row in zip(self.tasks, rows, strict=True):
            lines.append(display_row(row))
            if self.fields is None and task.report is not None:
                lines.append(f"    Report: {_display_detail(task.report)}")
        return [cell_type.build_markdown(kind=self._kind, type=self._kind, content="\n".join(lines))]

    def _descriptions(self) -> list[str]:
        lines = []
        relations: dict[RelationId, RelationDescription] = {}
        for name in dict.fromkeys(task.policy for task in self.tasks):
            policy = self.policies[name]
            relation = policy.relation
            line = f"Policy {name} (relation {relation.id})"
            if policy.description is not None:
                line += f" — {_display_detail(policy.description)}"
            lines.append(line)
            if relation.description is not None:
                relations[relation.id] = relation.description
        lines.extend(f"Relation {key} — {_display_detail(text)}" for key, text in relations.items())
        return lines

    def _field_value(self, task: TaskDetails, field: TaskField) -> str | None:
        """Only task IDs are numeric during ordering and checked strings in output."""
        value = task.field_value(field, self.policies[task.policy])
        return CheckedTaskId.build(value) if isinstance(value, int) else value

    def render_automation(self) -> list[OutputCell]:
        fields = self.fields if self.fields is not None else tuple(TaskField)
        cells: list[OutputCell] = []
        for task in self.tasks:
            values = {field.value: self._field_value(task, field) for field in fields}
            cells.append(AutomationOutputCell.build_meta(kind="task", type="task", **values))
        return cells


def _display_task_value(value: str | None, separator: str) -> str:
    """Keep projected values on one line and distinguish absent text from an empty or literal value."""
    if value is None:
        return "null"
    if value in ("", "null"):
        return json.dumps(value)
    return _display_name(value, separator=separator)


def _display_detail(text: str) -> str:
    if not text.strip():
        return json.dumps(text)
    lines = text.replace("\r\n", "\n").removesuffix("\n").split("\n")
    return "\n    ".join(line if line.isprintable() and line == line.strip() else json.dumps(line) for line in lines)


def _display_statuses(counts: Mapping[TaskStatus, int]) -> str:
    return ", ".join(
        f"{json.dumps(name) if ',' in name or '=' in name else _display_name(name, separator=None)}={count}"
        for name, count in counts.items()
    )


def _display_name(name: str, *, separator: str | None) -> str:
    if (
        not name.isprintable()
        or name != name.strip()
        or (separator is not None and separator in name)
        or name.endswith(_MISSING_SUFFIX)
        or any(character in name for character in ('"', "'", "\\"))
    ):
        return json.dumps(name)
    return name


def _display_file(artifact: str, state: FileState, *, separator: str | None) -> str:
    name = _display_name(artifact, separator=separator)
    return name + _MISSING_SUFFIX if state is FileState.missing else name


def _display_properties(name: str, properties: ResolvedProperties) -> str:
    fields = [name]
    fields.extend(
        f"{key}={_display_name(value, separator=_PROPERTY_SEPARATOR)}" for key, value in sorted(properties.items())
    )
    return "- " + _PROPERTY_SEPARATOR.join(fields)
