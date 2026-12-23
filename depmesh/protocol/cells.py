from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from typing import ClassVar, Literal

import pydantic
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.protocol.logic_cells import ContentCell
from llm_tool_cli.protocol.logic_cells.base import LogicCell
from llm_tool_cli.protocol.output_cells import AutomationOutputCell, HumanOutputCell, LLMOutputCell
from llm_tool_cli.protocol.output_cells.base import OutputCell

from depmesh.checks.entities import CheckDescription, CheckName, CheckStatus, RecordDetails
from depmesh.discovery.entities import QueryResult
from depmesh.domain.entities import FileState, RelationDescription, RelationDirection, RelationId
from depmesh.filesets import PropertyDefinitions
from depmesh.filesets.entities import FilesetName, ResolvedProperties

_MISSING_SUFFIX = " (missing)"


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
            lines.extend(f"- {_display_file(dependency.artifact, dependency.state)}" for dependency in dependencies)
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


def relation_cells(directions: tuple[RelationDirection, ...]) -> list[ContentCell]:
    cells: list[ContentCell] = []
    for direction in sorted(directions, key=lambda item: item.id):
        cells.append(
            ContentCell(
                kind="relation",
                media_type="text/markdown" if direction.description is not None else None,
                content=direction.description,
                meta={"type": "relation", "relation": direction.id},
            )
        )
    return cells


class FilesetCell(LogicCell):
    is_journal: Literal[False] = pydantic.Field(default=False, exclude=True)
    fileset: FilesetName
    properties: PropertyDefinitions

    def render_human(self) -> list[OutputCell]:
        return self._render(HumanOutputCell, _display_name(self.fileset))

    def render_llm(self) -> list[OutputCell]:
        return self._render(LLMOutputCell, _display_name(self.fileset))

    def render_automation(self) -> list[OutputCell]:
        return self._render(AutomationOutputCell, self.fileset)

    def _render(self, cell_type: type[OutputCell], name: str) -> list[OutputCell]:
        return [
            cell_type.build_meta(
                kind="fileset", type="fileset", fileset=name, properties=_property_metadata(self.properties)
            )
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
            f"- {_display_name(name)} {_property_metadata(properties)}"
            for name, properties in sorted(self.memberships.items())
        )
        return [
            cell_type.build_markdown(
                kind=self._kind,
                content=content,
                type=self._kind,
                artifact=_display_name(self.artifact),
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


class CheckScanCell(LogicCell):
    _kind: ClassVar[str] = "check_scan"

    is_journal: Literal[False] = pydantic.Field(default=False, exclude=True)
    statuses_by_check: Mapping[CheckName, Mapping[CheckStatus, int]]
    files_examined: int
    records_created: int
    records_removed: int

    @property
    def totals(self) -> Counter[CheckStatus]:
        totals: Counter[CheckStatus] = Counter()
        for counts in self.statuses_by_check.values():
            totals.update(counts)
        return totals

    def render_human(self) -> list[OutputCell]:
        return self._render_text(HumanOutputCell)

    def render_llm(self) -> list[OutputCell]:
        return self._render_text(LLMOutputCell)

    def _render_text(self, cell_type: type[OutputCell]) -> list[OutputCell]:
        totals = self.totals
        rows: list[tuple[str, str | int, str]] = [
            ("Check", "Pairs", "Statuses"),
            *(
                (name, sum(counts.values()), _display_statuses(counts))
                for name, counts in self.statuses_by_check.items()
            ),
            ("", "", ""),
            ("Total", totals.total(), _display_statuses(totals)),
            ("Files examined", self.files_examined, ""),
            ("Records created", self.records_created, ""),
            ("Records removed", self.records_removed, ""),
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
                    "checks": [
                        {
                            "check": name,
                            "pairs": sum(counts.values()),
                            "statuses": {status: count for status, count in counts.items()},
                        }
                        for name, counts in self.statuses_by_check.items()
                    ],
                    "pairs": totals.total(),
                    "statuses": {status: count for status, count in totals.items()},
                    "files_examined": self.files_examined,
                    "records_created": self.records_created,
                    "records_removed": self.records_removed,
                },
            )
        ]


class CheckRecordCell(LogicCell):
    _kind: ClassVar[str] = "check_record"

    is_journal: Literal[False] = pydantic.Field(default=False, exclude=True)
    record: RecordDetails
    relation: RelationId
    check_description: CheckDescription | None
    relation_description: RelationDescription | None

    def render_human(self) -> list[OutputCell]:
        return self._render_text(HumanOutputCell)

    def render_llm(self) -> list[OutputCell]:
        return self._render_text(LLMOutputCell)

    def _render_text(self, cell_type: type[OutputCell]) -> list[OutputCell]:
        record = self.record
        sections = []
        for label, text in (
            ("Check description", self.check_description),
            ("Relation description", self.relation_description),
            ("Report", record.report),
        ):
            if text is not None:
                # Preserve readable multiline reports while escaping control characters and edge whitespace.
                value = (
                    text
                    if text and text == text.strip() and text.replace("\n", "").isprintable()
                    else json.dumps(text)
                )
                sections.append(f"{label}\n{value}")
        return [
            cell_type.build(
                kind=self._kind,
                type=self._kind,
                media_type="text/markdown" if sections else None,
                content="\n\n".join(sections) or None,
                record_id=record.record_id,
                check=record.check,
                relation=self.relation,
                source=_display_name(record.source),
                source_state=record.source_state.value,
                target=_display_name(record.target),
                target_state=record.target_state.value,
                status=_display_name(record.status),
            )
        ]

    def render_automation(self) -> list[OutputCell]:
        return [
            AutomationOutputCell.build_meta(
                kind=self._kind,
                type=self._kind,
                **self.record.model_dump(mode="json"),
                relation=self.relation,
                check_description=self.check_description,
                relation_description=self.relation_description,
            )
        ]


def _display_statuses(counts: Mapping[CheckStatus, int]) -> str:
    return ", ".join(
        f"{json.dumps(name) if ',' in name or '=' in name else _display_name(name)}={count}"
        for name, count in counts.items()
    )


def _display_name(name: str) -> str:
    if (
        not name.isprintable()
        or name != name.strip()
        or name.endswith(_MISSING_SUFFIX)
        or any(character in name for character in ('"', "'", "\\"))
    ):
        return json.dumps(name)
    return name


def _display_file(artifact: str, state: FileState) -> str:
    name = _display_name(artifact)
    return name + _MISSING_SUFFIX if state is FileState.missing else name


def _property_metadata(properties: PropertyDefinitions | ResolvedProperties) -> list[str]:
    return [f"{name}={value}" for name, value in sorted(properties.items())]
