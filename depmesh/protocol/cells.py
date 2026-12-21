from __future__ import annotations

import json
from collections.abc import Mapping
from typing import ClassVar, Literal

import pydantic
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.protocol.logic_cells import ContentCell
from llm_tool_cli.protocol.logic_cells.base import LogicCell
from llm_tool_cli.protocol.output_cells import AutomationOutputCell, HumanOutputCell, LLMOutputCell
from llm_tool_cli.protocol.output_cells.base import OutputCell

from depmesh.checks.entities import CheckName
from depmesh.discovery.entities import QueryResult
from depmesh.domain.entities import FileState, RelationDirection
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
    pairs_by_check: Mapping[CheckName, int]
    files_examined: int

    @property
    def total_pairs(self) -> int:
        return sum(self.pairs_by_check.values())

    def render_human(self) -> list[OutputCell]:
        return self._render_text(HumanOutputCell)

    def render_llm(self) -> list[OutputCell]:
        return self._render_text(LLMOutputCell)

    def _render_text(self, cell_type: type[OutputCell]) -> list[OutputCell]:
        rows = [
            ("Check", "Pairs"),
            *self.pairs_by_check.items(),
            ("", ""),
            ("Total", self.total_pairs),
            ("Files examined", self.files_examined),
        ]
        name_width = max(len(name) for name, _ in rows)
        count_width = max(len(str(count)) for _, count in rows)
        lines = [f"{name:<{name_width}}  {count:>{count_width}}" if name else "" for name, count in rows]
        return [cell_type.build_markdown(kind=self._kind, type=self._kind, content="\n".join(lines))]

    def render_automation(self) -> list[OutputCell]:
        return [
            AutomationOutputCell(
                kind=self._kind,
                media_type=None,
                content=None,
                record={
                    "type": self._kind,
                    "checks": [{"check": name, "pairs": count} for name, count in self.pairs_by_check.items()],
                    "pairs": self.total_pairs,
                    "files_examined": self.files_examined,
                },
            )
        ]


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
