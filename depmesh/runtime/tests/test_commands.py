import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from llm_tool_cli.cli.errors import InvalidArguments
from llm_tool_cli.config import load_config
from llm_tool_cli.config.project import ProjectConfig, project_config
from llm_tool_cli.core.result import Err
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectConfigPath, ProjectPathId, ProjectRootPath
from llm_tool_cli.paths.errors import InvalidProjectPath, PathResolutionFailed
from llm_tool_cli.protocol import Protocol
from pytest_mock import MockerFixture

from depmesh.checks import FileSelectorCache, file_selector_cache
from depmesh.checks.entities import CheckFileSelection, CheckName, ModeName, PairSelectionPolicy
from depmesh.checks.errors import FileSelectorFailed, MissingCheckMode
from depmesh.discovery import query
from depmesh.discovery.entities import RelationPair
from depmesh.discovery.errors import UnknownRelationFilter
from depmesh.domain.entities import ArtifactId, Dependency, FileState, RelationId
from depmesh.filesets import FilesetDefinition, FilesetDiscovery, GlobSelection, PropertyTemplate
from depmesh.protocol.cells import DependenciesCell, FilesetCell, FilesetMembershipsCell
from depmesh.runtime import commands
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace


@pytest.fixture
def project(tmp_path: Path) -> PathInput:
    (tmp_path / "depmesh.toml").write_text(
        """version = 3
[relations.tests]
reverse_id = "tested_by"
description = "Related tests."
reverse_description = "Tested modules."
rules = [
    "code[module=$M] => named_tests[module=$M]",
    "code => shared_test",
]

[relations.docs]
reverse_id = "docs_for"
rules = ["code => readme"]

[checks.documentation]
relation = "docs"

[checks.review]
relation = "docs_for"
modes.default = { files = "changes", policy = "target" }

[checks.coverage]
relation = "tests"
modes.default = { files = "changes", policy = "source" }
modes.feature = { files = "changes", policy = "both" }

[filesets]
readme = "@/README.md"
shared_test = "@/tests/shared.py"

[filesets.code]
files = "@/src/{*module}.py"
properties = { module = "{module}" }

[filesets.named_tests]
files = "@/tests/{*module}.py"
properties = { module = "{module}" }

[file_selectors]
""" f'changes = ["{sys.executable}", "changes.py"]\n',
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    for path in ("README.md", "tests/a.py", "tests/b.py"):
        (tmp_path / path).touch()
    return PathInput(tmp_path)


@pytest.fixture
def workspace_scope(project: PathInput) -> Iterator[None]:
    path = ProjectConfigPath(project / "depmesh.toml")
    config = load_config(path, Config).unwrap()
    validate_declarations(config).unwrap()
    with project_config.scope(ProjectConfig(config_path=path)), workspace.scope(construct_workspace(config)):
        yield


@pytest.mark.usefixtures("workspace_scope")
class TestArtifactQueryContext:
    def test_returns_active_workspace_and_resolved_project_root(self, project: PathInput) -> None:
        assert commands._artifact_query_context().unwrap() == (workspace.get(), ProjectRootPath(project.resolve()))

    def test_propagates_root_resolution_failure(self, project: PathInput, mocker: MockerFixture) -> None:
        error = PathResolutionFailed(path=str(project), reason="denied")
        mocker.patch.object(commands, "resolve_project_root", return_value=Err([error]))

        assert commands._artifact_query_context().unwrap_err() == [error]


class TestNormalizeInputArtifacts:
    @pytest.fixture
    def root(self, tmp_path: Path) -> ProjectRootPath:
        return ProjectRootPath(tmp_path.resolve())

    def test_sorts_and_deduplicates_mixed_paths(self, root: ProjectRootPath) -> None:
        cwd = PathInput(root / "src")
        artifacts = [
            ArtifactId("b.py"),
            ArtifactId("@/src/./a.py"),
            ArtifactId("./a.py"),
            ArtifactId(str(cwd / "b.py")),
            ArtifactId("b.py"),
        ]

        assert commands.normalize_input_artifacts(artifacts, root, cwd=cwd).unwrap() == [
            ProjectPathId("@/src/a.py"),
            ProjectPathId("@/src/b.py"),
        ]

    @pytest.mark.parametrize("base", [None, "nested"])
    def test_rejects_empty_path_with_shared_diagnostic(self, root: ProjectRootPath, base: str | None) -> None:
        cwd = None if base is None else PathInput(root / base)

        result = commands.normalize_input_artifacts([ArtifactId("")], root, cwd=cwd)

        assert result.unwrap_err() == [InvalidArguments(reason=InvalidProjectPath(path="").format_message())]

    def test_dot_identifies_explicit_non_root_base(self, root: ProjectRootPath) -> None:
        result = commands.normalize_input_artifacts([ArtifactId(".")], root, cwd=PathInput(root / "nested"))

        assert result.unwrap() == [ProjectPathId("@/nested")]

    def test_empty_input(self, root: ProjectRootPath) -> None:
        assert commands.normalize_input_artifacts([], root).unwrap() == []


@pytest.mark.usefixtures("workspace_scope")
class TestSelectedRelationIds:
    @pytest.mark.parametrize("filters", [None, []])
    def test_omitted_filters_select_all_directions(self, filters: list[RelationId] | None) -> None:
        result = commands.selected_relation_ids(workspace.get().directions_by_id, filters)

        assert result.unwrap() == {"docs", "docs_for", "tests", "tested_by"}

    def test_repeated_filters_select_each_direction_once(self) -> None:
        result = commands.selected_relation_ids(
            workspace.get().directions_by_id, [RelationId("docs_for"), RelationId("docs"), RelationId("docs_for")]
        )

        assert result.unwrap() == {"docs", "docs_for"}

    def test_reports_first_unknown_filter_in_argument_order(self) -> None:
        result = commands.selected_relation_ids(
            workspace.get().directions_by_id, [RelationId("tests"), RelationId("zeta"), RelationId("absent")]
        )

        assert result.unwrap_err() == [UnknownRelationFilter(relation=RelationId("zeta"))]


@pytest.mark.usefixtures("workspace_scope")
class TestResolveCheckSelections:
    def test_applies_both_filters_before_resolving_paths_without_discovery(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        (project / "changes.py").write_text("print('README.md')")
        (project / "src").symlink_to(project / "tests")
        review = CheckName("review")

        with file_selector_cache.scope(FileSelectorCache(workspace.get().file_selectors)):
            selections = commands.resolve_check_selections(
                ModeName("default"),
                check_names=[review, CheckName("coverage")],
                relation_filters=[RelationId("docs")],
            ).unwrap()

        paths = frozenset({ProjectPathId("@/README.md")})
        assert selections == {review: CheckFileSelection(paths=paths, policy=PairSelectionPolicy.target)}
        assert collected_output.cells == []

    def test_empty_intersection_needs_no_selector_cache(self) -> None:
        result = commands.resolve_check_selections(ModeName("feature"), relation_filters=[RelationId("docs")])

        assert result.unwrap() == {}

    def test_reports_mode_errors_before_requesting_selectors(self) -> None:
        feature = ModeName("feature")
        review = CheckName("review")

        result = commands.resolve_check_selections(feature, check_names=[CheckName("coverage"), review])

        assert result.unwrap_err() == [MissingCheckMode(check=review, mode=feature)]

    def test_propagates_selector_failure_after_mode_selection(self, project: PathInput) -> None:
        (project / "changes.py").write_text("raise SystemExit(7)")

        with file_selector_cache.scope(FileSelectorCache(workspace.get().file_selectors)):
            result = commands.resolve_check_selections(ModeName("default"))

        assert result.unwrap_err() == [FileSelectorFailed(scope=("file selector `changes`",), returncode=7, stderr="")]


@pytest.mark.usefixtures("workspace_scope")
class TestDiscoverPairsByCheck:
    @pytest.mark.parametrize(
        ("policy", "expected"),
        [
            (PairSelectionPolicy.source, {("@/b", "@/c")}),
            (PairSelectionPolicy.target, {("@/a", "@/b")}),
            (PairSelectionPolicy.both, set()),
            (PairSelectionPolicy.either, {("@/a", "@/b"), ("@/b", "@/c")}),
        ],
    )
    def test_applies_policy_to_canonical_pairs_using_only_the_selected_middle_path(
        self, policy: PairSelectionPolicy, expected: set[tuple[str, str]]
    ) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {"a": "@/a", "b": "@/b", "c": "@/c"},
                "relations": {"links": {"reverse_id": "linked_by", "rules": ["a => b", "b => c"]}},
            }
        )
        validate_declarations(config).unwrap()
        selection = CheckFileSelection(paths=frozenset({ProjectPathId("@/b")}), policy=policy)

        with workspace.scope(construct_workspace(config)):
            (relation,) = workspace.get().relations
            pairs = commands.discover_pairs_by_check(FilesetDiscovery(), relation, selection).unwrap()

        assert pairs == {
            RelationPair(source=ProjectPathId(source), target=ProjectPathId(target)) for source, target in expected
        }

    @pytest.mark.parametrize(
        ("paths", "expected_sources"),
        [
            (None, {"@/src/a.py"}),
            (frozenset({ProjectPathId("@/src/b.py")}), {"@/src/b.py"}),
            (frozenset(), set()),
        ],
        ids=["unrestricted", "explicit-missing-path", "empty"],
    )
    def test_scans_source_glob_once_for_unrestricted_selection_and_skips_it_for_explicit_paths(
        self,
        project: PathInput,
        mocker: MockerFixture,
        collected_output: CollectingEmitter,
        paths: frozenset[ProjectPathId] | None,
        expected_sources: set[str],
    ) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        _, docs = workspace.get().relations
        selection = CheckFileSelection(paths=paths, policy=PairSelectionPolicy.either)
        discover = mocker.spy(GlobSelection, "discover_matches")

        pairs = commands.discover_pairs_by_check(FilesetDiscovery(), docs, selection).unwrap()

        assert pairs == {
            RelationPair(source=ProjectPathId(source), target=ProjectPathId("@/README.md"))
            for source in expected_sources
        }
        assert discover.call_count == (1 if paths is None else 0)
        assert collected_output.cells == []

    @pytest.mark.parametrize(
        "paths", [None, frozenset({ProjectPathId("@/README.md")})], ids=["path-discovery", "pair-discovery"]
    )
    def test_preserves_discovery_failure_and_rule_scope(
        self, project: PathInput, paths: frozenset[ProjectPathId] | None
    ) -> None:
        (project / "src").symlink_to(project / "tests")
        _, docs = workspace.get().relations
        selection = CheckFileSelection(paths=paths, policy=PairSelectionPolicy.either)

        (error,) = commands.discover_pairs_by_check(FilesetDiscovery(), docs, selection).unwrap_err()

        assert isinstance(error, InvalidProjectPath)
        assert error.scope == ("rule `code => readme` (`docs`)", "source", "rule selection", "fileset `code`")


@pytest.mark.usefixtures("workspace_scope")
class TestDiscoverPairsByChecks:
    def test_empty_selection(self) -> None:
        assert commands.discover_pairs_by_checks({}).unwrap() == {}

    def test_keeps_canonical_pairs_and_empty_results_in_selection_order(
        self, collected_output: CollectingEmitter
    ) -> None:
        module = ProjectPathId("@/src/a.py")
        paths = frozenset({module})
        selections = {
            CheckName("review"): CheckFileSelection(paths=paths, policy=PairSelectionPolicy.source),
            CheckName("coverage"): CheckFileSelection(paths=paths, policy=PairSelectionPolicy.either),
            CheckName("documentation"): CheckFileSelection(paths=paths, policy=PairSelectionPolicy.target),
        }

        pairs = commands.discover_pairs_by_checks(selections).unwrap()

        assert list(pairs) == list(selections)
        assert pairs == {
            "review": {RelationPair(module, ProjectPathId("@/README.md"))},
            "coverage": {
                RelationPair(module, ProjectPathId("@/tests/a.py")),
                RelationPair(module, ProjectPathId("@/tests/shared.py")),
            },
            "documentation": set(),
        }
        assert collected_output.cells == []

    def test_shares_fileset_discovery_only_within_one_call(self, project: PathInput, mocker: MockerFixture) -> None:
        selection = CheckFileSelection(paths=None, policy=PairSelectionPolicy.either)
        selections = {CheckName("documentation"): selection, CheckName("review"): selection}
        discover = mocker.spy(GlobSelection, "discover_matches")

        assert commands.discover_pairs_by_checks(selections).unwrap() == {"documentation": set(), "review": set()}
        assert discover.call_count == 1

        (project / "src").mkdir()
        (project / "src/a.py").touch()
        pairs = commands.discover_pairs_by_checks(selections).unwrap()

        pair = RelationPair(ProjectPathId("@/src/a.py"), ProjectPathId("@/README.md"))
        assert pairs == {"documentation": {pair}, "review": {pair}}
        assert discover.call_count == 2

    def test_stops_at_first_discovery_failure(self, project: PathInput, mocker: MockerFixture) -> None:
        (project / "src").symlink_to(project / "tests")
        unrestricted = CheckFileSelection(paths=None, policy=PairSelectionPolicy.either)
        selections = {
            CheckName("review"): CheckFileSelection(paths=frozenset(), policy=PairSelectionPolicy.either),
            CheckName("documentation"): unrestricted,
            CheckName("coverage"): unrestricted,
        }
        discover = mocker.spy(commands, "discover_pairs_by_check")

        (error,) = commands.discover_pairs_by_checks(selections).unwrap_err()

        assert isinstance(error, InvalidProjectPath)
        assert error.scope == ("rule `code => readme` (`docs`)", "source", "rule selection", "fileset `code`")
        assert discover.call_count == 2


@pytest.mark.usefixtures("workspace_scope")
class TestDependencies:
    def test_merges_inputs_into_complete_cell_without_cli(
        self,
        collected_output: CollectingEmitter,
        project: PathInput,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        cwd = project / "src"
        cwd.mkdir()

        commands.dependencies(
            [ArtifactId("b.py"), ArtifactId("@/src/a.py"), ArtifactId("./a.py")],
            [],
            cwd=PathInput(cwd),
        ).unwrap()
        cell = collected_output.cells[-1]
        assert isinstance(cell, DependenciesCell)

        assert cell.result.dependencies == (
            Dependency(relation=RelationId("docs"), artifact=ArtifactId("@/README.md"), state=FileState.present),
            Dependency(relation=RelationId("tests"), artifact=ArtifactId("@/tests/a.py"), state=FileState.present),
            Dependency(relation=RelationId("tests"), artifact=ArtifactId("@/tests/b.py"), state=FileState.present),
            Dependency(
                relation=RelationId("tests"), artifact=ArtifactId("@/tests/shared.py"), state=FileState.missing
            ),
        )
        assert {direction.id: direction.description for direction in cell.directions} == {
            "tests": "Related tests.",
            "tested_by": "Tested modules.",
            "docs": None,
            "docs_for": None,
        }
        assert capsys.readouterr() == ("", "")

    def test_discovers_shared_fileset_once_per_invocation(
        self, collected_output: CollectingEmitter, project: PathInput, mocker: MockerFixture
    ) -> None:
        artifacts = [ArtifactId("@/src/a.py"), ArtifactId("@/src/new.py")]
        discover = mocker.spy(GlobSelection, "discover_matches")

        commands.dependencies(artifacts, [RelationId("tests")], cwd=project).unwrap()
        assert discover.call_count == 1

        (project / "tests/new.py").touch()
        commands.dependencies(artifacts, [RelationId("tests")], cwd=project).unwrap()

        assert discover.call_count == 2
        initial, updated = collected_output.cells
        assert isinstance(initial, DependenciesCell)
        assert isinstance(updated, DependenciesCell)
        new_test = Dependency(
            relation=RelationId("tests"), artifact=ArtifactId("@/tests/new.py"), state=FileState.present
        )
        assert new_test not in initial.result.dependencies
        assert new_test in updated.result.dependencies

    def test_checks_each_output_state_once_across_inputs_rules_and_directions(
        self, collected_output: CollectingEmitter, project: PathInput, mocker: MockerFixture
    ) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {"docs": "@/future.md | @/README.md"},
                "relations": {"links": {"reverse_id": "linked_by", "rules": ["docs => docs", "docs => docs"]}},
            }
        )
        validate_declarations(config).unwrap()
        artifacts = [ArtifactId("@/future.md"), ArtifactId("README.md"), ArtifactId("future.md")]
        state = mocker.spy(query, "file_state")

        with workspace.scope(construct_workspace(config)):
            commands.dependencies(artifacts, [], cwd=project).unwrap()

        assert sorted(call.args[0] for call in state.call_args_list) == ["@/README.md", "@/future.md"]
        (cell,) = collected_output.cells
        assert isinstance(cell, DependenciesCell)
        assert cell.result.dependencies == tuple(
            Dependency(relation=RelationId(relation), artifact=ArtifactId(artifact), state=file_state)
            for relation in ("linked_by", "links")
            for artifact, file_state in (("@/README.md", FileState.present), ("@/future.md", FileState.missing))
        )

    def test_evaluates_distinct_paths_in_order_with_both_selected_directions(
        self, collected_output: CollectingEmitter, project: PathInput, mocker: MockerFixture
    ) -> None:
        cwd = PathInput(project / "src")
        cwd.mkdir()
        (cwd / "a.py").touch()
        artifacts = [ArtifactId("a.py"), ArtifactId("@/README.md"), ArtifactId("@/src/./a.py")]
        collect = mocker.spy(commands, "collect_dependency_matches")

        commands.dependencies(
            artifacts, [RelationId("docs"), RelationId("docs_for"), RelationId("docs")], cwd=cwd
        ).unwrap()

        assert [call.args[2] for call in collect.call_args_list] == ["@/README.md", "@/src/a.py"]
        cell = collected_output.cells[-1]
        assert isinstance(cell, DependenciesCell)
        assert cell.result.dependencies == (
            Dependency(relation=RelationId("docs"), artifact=ArtifactId("@/README.md"), state=FileState.present),
            Dependency(relation=RelationId("docs_for"), artifact=ArtifactId("@/src/a.py"), state=FileState.present),
        )

    @pytest.mark.parametrize("artifacts", [[], [ArtifactId("@/unmatched")]])
    def test_empty_result(
        self,
        collected_output: CollectingEmitter,
        project: PathInput,
        artifacts: list[ArtifactId],
    ) -> None:
        commands.dependencies(artifacts, [], cwd=project).unwrap()
        cell = collected_output.cells[-1]
        assert isinstance(cell, DependenciesCell)

        assert cell.result.dependencies == ()
        assert cell.render(Protocol.automation) == []

    def test_unknown_relation_precedes_input_validation(self, project: PathInput) -> None:
        failures = commands.dependencies(
            [ArtifactId("@/../outside")], [RelationId("unknown")], cwd=project
        ).unwrap_err()

        assert failures == [UnknownRelationFilter(relation=RelationId("unknown"))]

    def test_invalid_input_becomes_argument_error_with_original_spelling(self, project: PathInput) -> None:
        artifact = ArtifactId("@/src//./../../outside")
        failures = commands.dependencies([artifact], [], cwd=project).unwrap_err()

        assert failures == [InvalidArguments(reason=InvalidProjectPath(path=artifact).format_message())]

    def test_root_failure_precedes_unknown_filter_and_invalid_path(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        error = PathResolutionFailed(path=str(project), reason="denied")
        mocker.patch.object(commands, "resolve_project_root", return_value=Err([error]))

        assert commands.dependencies(
            [ArtifactId("@/../outside")], [RelationId("unknown")], cwd=project
        ).unwrap_err() == [error]

    def test_input_resolution_failure_is_preserved(self, project: PathInput, mocker: MockerFixture) -> None:
        error = PathResolutionFailed(path="~/a.py", reason="home unavailable")
        mocker.patch.object(commands, "normalize_path", return_value=Err([error]))

        assert commands.dependencies([ArtifactId("~/a.py")], [], cwd=project).unwrap_err() == [error]

    def test_query_failure_is_not_an_argument_error(self, project: PathInput) -> None:
        linked = project / "tests/shared.py"
        linked.symlink_to(project / "tests/a.py")

        (error,) = commands.dependencies([ArtifactId("@/src/a.py")], [], cwd=project).unwrap_err()

        assert isinstance(error, InvalidProjectPath)
        assert error.path == str(linked)


class TestRelations:
    @pytest.mark.usefixtures("workspace_scope")
    def test_returns_ordered_cells(
        self, collected_output: CollectingEmitter, capsys: pytest.CaptureFixture[str]
    ) -> None:
        commands.relations().unwrap()
        cells = collected_output.cells

        assert [cell.model_dump()["meta"] for cell in cells] == [
            {"type": "relation", "relation": "docs"},
            {"type": "relation", "relation": "docs_for"},
            {"type": "relation", "relation": "tested_by"},
            {"type": "relation", "relation": "tests"},
        ]
        assert [cell.model_dump()["content"] for cell in cells] == [None, None, "Tested modules.", "Related tests."]
        assert capsys.readouterr() == ("", "")

    def test_empty_configuration(self, collected_output: CollectingEmitter) -> None:
        with workspace.scope(construct_workspace(Config(version=3))):
            commands.relations().unwrap()

        assert collected_output.cells == []


class TestListFilesets:
    @pytest.mark.usefixtures("workspace_scope")
    def test_catalog_lists_ordered_definitions(self, collected_output: CollectingEmitter) -> None:
        commands.list_filesets().unwrap()

        definitions = []
        for cell in collected_output.cells:
            assert isinstance(cell, FilesetCell)
            definitions.append((cell.fileset, cell.properties))
        assert definitions == [
            ("code", {"module": PropertyTemplate("{module}")}),
            ("named_tests", {"module": PropertyTemplate("{module}")}),
            ("readme", {}),
            ("shared_test", {}),
        ]

    def test_empty_catalog(self, collected_output: CollectingEmitter) -> None:
        with workspace.scope(construct_workspace(Config(version=3))):
            commands.list_filesets().unwrap()

        assert collected_output.cells == []


@pytest.mark.usefixtures("workspace_scope")
class TestInspectFilesetMemberships:
    def test_shares_matches_only_within_one_inspection(
        self, collected_output: CollectingEmitter, project: PathInput, mocker: MockerFixture
    ) -> None:
        evaluate = mocker.spy(FilesetDefinition, "match_steps")
        for path in ("@/a.py", "@/b.py"):
            config = Config.model_validate({"version": 3, "filesets": {"base": path, "alias": "base"}})
            validate_declarations(config).unwrap()
            with workspace.scope(construct_workspace(config)):
                commands.inspect_fileset_memberships([ArtifactId("@/a.py")], cwd=project).unwrap()

            assert evaluate.call_count == 2
            evaluate.reset_mock()
            assert len(collected_output.cells) == 1

    def test_memberships_use_sorted_distinct_paths(
        self, collected_output: CollectingEmitter, project: PathInput
    ) -> None:
        artifacts = [
            ArtifactId("@/tests/shared.py"),
            ArtifactId("src/b.py"),
            ArtifactId("@/src/./b.py"),
            ArtifactId(str(project / "src/b.py")),
            ArtifactId("@/src/a.py"),
            ArtifactId("@/unmatched.txt"),
        ]
        (project / "src").mkdir()
        (project / "src/b.py").touch()

        commands.inspect_fileset_memberships(artifacts, cwd=project).unwrap()

        results = []
        for cell in collected_output.cells:
            assert isinstance(cell, FilesetMembershipsCell)
            results.append((cell.artifact, cell.state, cell.memberships))
        assert results == [
            ("@/src/a.py", FileState.missing, {"code": {"module": "a"}}),
            ("@/src/b.py", FileState.present, {"code": {"module": "b"}}),
            ("@/tests/shared.py", FileState.missing, {"named_tests": {"module": "shared"}, "shared_test": {}}),
        ]

    def test_directory_has_no_memberships(self, collected_output: CollectingEmitter, project: PathInput) -> None:
        (project / "src/folder.py").mkdir(parents=True)

        commands.inspect_fileset_memberships([ArtifactId("@/src/folder.py")], cwd=project).unwrap()

        assert collected_output.cells == []

    def test_invalid_input_becomes_argument_error(
        self, collected_output: CollectingEmitter, project: PathInput
    ) -> None:
        failures = commands.inspect_fileset_memberships([ArtifactId("@/../outside")], cwd=project).unwrap_err()

        assert failures == [InvalidArguments(reason=InvalidProjectPath(path="@/../outside").format_message())]
        assert collected_output.cells == []
