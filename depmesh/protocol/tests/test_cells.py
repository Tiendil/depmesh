import json

import pydantic
import pytest
from llm_tool_cli.core.entities import ToolName
from llm_tool_cli.paths import ProjectPathId
from llm_tool_cli.protocol import Protocol
from llm_tool_cli.protocol.output_cells import AutomationOutputCell, HumanOutputCell, LLMOutputCell
from llm_tool_cli.protocol.output_cells.base import OutputCell, RenderContext
from llm_tool_cli.protocol.tests.helpers import cell_payloads

from depmesh.discovery.entities import QueryResult
from depmesh.domain.entities import (
    ArtifactId,
    Dependency,
    FileState,
    RelationDescription,
    RelationDirection,
    RelationId,
)
from depmesh.filesets import PropertyTemplate
from depmesh.filesets.entities import DeclaredPropertyName, FilesetName, PropertyValue
from depmesh.protocol.cells import DependenciesCell, fileset_cell, fileset_memberships_cell, relation_cells


def dependency(relation: str, artifact: str, state: FileState = FileState.present) -> Dependency:
    return Dependency(relation=RelationId(relation), artifact=ArtifactId(artifact), state=state)


def direction(id_: str, description: str | None = None) -> RelationDirection:
    return RelationDirection(
        id=RelationId(id_),
        description=RelationDescription(description) if description is not None else None,
    )


def payloads(cells: list[OutputCell]) -> list[dict[str, object]]:
    return [cell.model_dump(exclude={"id"}) for cell in cells]


class TestDependenciesCell:
    def test_model_validate__rejects_journal_delivery(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="is_journal"):
            DependenciesCell.model_validate(
                {"result": QueryResult(dependencies=()), "directions": (), "is_journal": True}
            )

    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_render__repeated_calls_preserve_payloads_and_input(self, protocol: Protocol) -> None:
        cell = DependenciesCell(
            result=QueryResult(dependencies=(dependency("tests", "@/a.py"),)),
            directions=(direction("tests", "Tests for café."),),
        )
        original = cell.model_dump()

        first = cell.render(protocol)
        cell.render(Protocol.automation)
        second = cell.render(protocol)

        assert payloads(first) == payloads(second)
        assert {output.id for output in first}.isdisjoint(output.id for output in second)
        assert cell.model_dump() == original

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__grouped_markdown_is_sorted_and_deduplicated(self, protocol: Protocol) -> None:
        result = QueryResult(
            dependencies=(
                dependency("tests", "@/tests/b.py"),
                dependency("specs", "@/specs/a.md"),
                dependency("tests", "@/tests/a.py", FileState.missing),
                dependency("tests", "@/tests/a.py", FileState.missing),
            )
        )

        cells = DependenciesCell(result=result, directions=(direction("tests", "Tests for café."),)).render(protocol)

        assert payloads(cells) == [
            {
                "kind": "dependencies",
                "media_type": "text/markdown",
                "content": "- @/specs/a.md",
                "meta": {"type": "dependencies", "relation": "specs"},
            },
            {
                "kind": "dependencies",
                "media_type": "text/markdown",
                "content": "Tests for café.\n\n- @/tests/a.py (missing)\n- @/tests/b.py",
                "meta": {"type": "dependencies", "relation": "tests"},
            },
        ]

    def test_render__automation_keeps_individual_structured_dependencies(self) -> None:
        result = QueryResult(
            dependencies=(
                dependency("tests", "@/b.py", FileState.missing),
                dependency("imports", "@/a.py"),
                dependency("tests", "@/a.py"),
                dependency("tests", "@/a.py"),
            )
        )

        cells = DependenciesCell(result=result, directions=()).render(Protocol.automation)

        assert payloads(cells) == [
            {
                "kind": "dependency",
                "media_type": None,
                "content": None,
                "meta": {"type": "dependency", "relation": "imports", "dependency": "@/a.py", "state": "present"},
            },
            {
                "kind": "dependency",
                "media_type": None,
                "content": None,
                "meta": {"type": "dependency", "relation": "tests", "dependency": "@/a.py", "state": "present"},
            },
            {
                "kind": "dependency",
                "media_type": None,
                "content": None,
                "meta": {"type": "dependency", "relation": "tests", "dependency": "@/b.py", "state": "missing"},
            },
        ]

    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_render__empty_result(self, protocol: Protocol) -> None:
        assert DependenciesCell(result=QueryResult(dependencies=()), directions=()).render(protocol) == []

    @pytest.mark.parametrize("description", [None, "Artifacts tested by this artifact."])
    def test_render__optional_description(self, description: str | None) -> None:
        cells = DependenciesCell(
            result=QueryResult(dependencies=(dependency("tested_by", "@/a.py"),)),
            directions=(direction("tested_by", description),),
        ).render(Protocol.llm)

        prefix = f"{description}\n\n" if description else ""
        assert cells[0].content == prefix + "- @/a.py"

    @pytest.mark.parametrize(
        ("protocol", "cell_type"),
        [
            (Protocol.human, HumanOutputCell),
            (Protocol.llm, LLMOutputCell),
            (Protocol.automation, AutomationOutputCell),
        ],
    )
    def test_render__results_use_selected_output_type(self, protocol: Protocol, cell_type: type[OutputCell]) -> None:
        cell = DependenciesCell(
            result=QueryResult(dependencies=(dependency("tests", "@/a.py"),)),
            directions=(),
        )

        outputs = cell.render(protocol)

        assert len(outputs) == 1
        assert all(isinstance(output, cell_type) for output in outputs)


class TestRelationCells:
    def test_sorted_cells_use_description_as_content_and_preserve_direction_ids(self) -> None:
        cells = relation_cells((direction("tests", "Tests for café."), direction("imports")))

        assert [cell.model_dump() for cell in cells] == [
            {
                "kind": "relation",
                "media_type": None,
                "content": None,
                "meta": {"type": "relation", "relation": "imports"},
            },
            {
                "kind": "relation",
                "media_type": "text/markdown",
                "content": "Tests for café.",
                "meta": {"type": "relation", "relation": "tests"},
            },
        ]

    def test_empty(self) -> None:
        assert relation_cells(()) == []


class TestFilesetCell:
    @pytest.mark.parametrize("protocol", list(Protocol))
    def test_projects_sorted_property_definitions(self, protocol: Protocol) -> None:
        cell = fileset_cell(
            FilesetName("modules"),
            {
                DeclaredPropertyName("module"): PropertyTemplate("{module}"),
                DeclaredPropertyName("kind"): PropertyTemplate(" detail=value "),
            },
        )

        assert not cell.is_journal
        assert payloads(cell.render(protocol)) == [
            {
                "kind": "fileset",
                "media_type": None,
                "content": None,
                "meta": {
                    "type": "fileset",
                    "fileset": "modules",
                    "properties": ["kind= detail=value ", "module={module}"],
                },
            }
        ]


class TestFilesetMembershipsCell:
    def test_render__automation_preserves_nested_memberships(self) -> None:
        cell = fileset_memberships_cell(
            ProjectPathId("@/src/api.py"),
            FileState.missing,
            {
                FilesetName("modules"): {
                    DeclaredPropertyName("module"): PropertyValue("api"),
                    DeclaredPropertyName("kind"): PropertyValue("detail = value"),
                },
                FilesetName("application"): {},
            },
        )
        context = RenderContext(index=0, total=1, tool_name=ToolName("depmesh"))

        assert not cell.is_journal
        outputs = cell.render(Protocol.automation)
        assert [output.kind for output in outputs] == ["fileset_memberships"]
        assert cell_payloads([json.loads(output.render(context)) for output in outputs]) == [
            {
                "type": "fileset_memberships",
                "artifact": "@/src/api.py",
                "state": "missing",
                "memberships": {
                    "application": {},
                    "modules": {"kind": "detail = value", "module": "api"},
                },
                "content": None,
            }
        ]

    @pytest.mark.parametrize("protocol", [Protocol.human, Protocol.llm])
    def test_render__text_sorts_memberships_and_reports_state(self, protocol: Protocol) -> None:
        cell = fileset_memberships_cell(
            ProjectPathId("@/src/api.py"),
            FileState.missing,
            {
                FilesetName("modules"): {
                    DeclaredPropertyName("module"): PropertyValue("api"),
                    DeclaredPropertyName("kind"): PropertyValue(" detail=value "),
                },
                FilesetName("application"): {},
            },
        )

        assert payloads(cell.render(protocol)) == [
            {
                "kind": "fileset_memberships",
                "media_type": "text/markdown",
                "content": "- application []\n- modules ['kind= detail=value ', 'module=api']",
                "meta": {
                    "type": "fileset_memberships",
                    "artifact": "@/src/api.py",
                    "state": "missing",
                },
            }
        ]
