from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

import pydantic
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.protocol.logic_cells import ContentCell
from llm_tool_cli.protocol.logic_cells.base import LogicCell
from llm_tool_cli.protocol.output_cells import AutomationOutputCell, HumanOutputCell, LLMOutputCell
from llm_tool_cli.protocol.output_cells.base import OutputCell

from depmesh.discovery.entities import QueryResult
from depmesh.domain.entities import FileState, RelationDirection
from depmesh.filesets import PropertyDefinitions
from depmesh.filesets.entities import FilesetName, ResolvedProperties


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
        cells: list[OutputCell] = [
            AutomationOutputCell.build_meta(
                kind="dependency",
                type="dependency",
                relation=dependency.relation,
                dependency=dependency.artifact,
                state=dependency.state.value,
            )
            for dependencies in self.result.grouped_by_relation_id().values()
            for dependency in dependencies
        ]
        return cells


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


def fileset_cell(fileset: FilesetName, properties: PropertyDefinitions) -> ContentCell:
    return ContentCell(
        kind="fileset",
        meta={"type": "fileset", "fileset": fileset, "properties": _property_metadata(properties)},
    )


class FilesetMembershipsCell(LogicCell):
    is_journal: Literal[False] = pydantic.Field(default=False, exclude=True)
    text_cell: ContentCell
    automation_record: dict[str, pydantic.JsonValue]

    def render_human(self) -> list[OutputCell]:
        return self.text_cell.render_human()

    def render_llm(self) -> list[OutputCell]:
        return self.text_cell.render_llm()

    def render_automation(self) -> list[OutputCell]:
        return [
            AutomationOutputCell(
                kind=self.text_cell.kind,
                media_type=None,
                content=None,
                record=self.automation_record,
            )
        ]


def fileset_memberships_cell(
    artifact: ProjectPathId, state: FileState, filesets: Mapping[FilesetName, ResolvedProperties]
) -> FilesetMembershipsCell:
    kind = "fileset_memberships"
    metadata = {"type": kind, "artifact": artifact, "state": state.value}
    entries = sorted(filesets.items())
    content = "\n".join(f"- {name} {_property_metadata(properties)}" for name, properties in entries)
    text_cell = ContentCell(kind=kind, meta={**metadata}, media_type="text/markdown", content=content)

    return FilesetMembershipsCell(
        text_cell=text_cell,
        automation_record={
            **metadata,
            "memberships": {
                name: {property_name: value for property_name, value in properties.items()}
                for name, properties in entries
            },
        },
    )


def _display_file(artifact: str, state: FileState) -> str:
    return f"{artifact} (missing)" if state is FileState.missing else artifact


def _property_metadata(properties: PropertyDefinitions | ResolvedProperties) -> list[str]:
    return [f"{name}={value}" for name, value in sorted(properties.items())]
