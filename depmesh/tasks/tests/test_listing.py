import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.core.result import Err
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectPathId
from llm_tool_cli.runtime import runtime_config
from pytest_mock import MockerFixture

from depmesh import storage
from depmesh.domain.entities import FilesetName, FileState
from depmesh.filesets import FilesetCache, fileset_cache
from depmesh.filesets.errors import FilesetCommandFailed, InvalidFilesetExpression, UnknownFilesetArgument
from depmesh.policies.entities import (
    PENDING,
    ActionRequestConfig,
    EndpointMatch,
    FilesetExpression,
    PolicyDefinition,
    PolicyDescription,
    PolicyFileSelection,
    PolicyName,
    StatusDescription,
    TaskField,
    TaskFiles,
    TaskFilters,
    TaskId,
    TaskLimit,
    TaskQueryScope,
    TaskReport,
    TaskSelection,
    TaskStatus,
)
from depmesh.policies.errors import UnknownPolicy
from depmesh.policies.tests.make import STATUS_DEFINITIONS, STATUS_FIELDS
from depmesh.storage.errors import TaskDatabaseError
from depmesh.storage.tests.helpers import deactivate_tasks, read_tasks, seed_completed_result, storage_scope
from depmesh.tasks import apply_decisions, load_processing_state, processing_frontier, resolve_task_selection
from depmesh.tasks.errors import StatusNotAllowed
from depmesh.tasks.listing import (
    _load_precedence_graph,
    _restrict_to_frontier,
    _select_tasks,
    _with_reports,
    delete_tasks,
    delete_unconfigured_tasks,
    query_selected_tasks,
    query_tasks,
    summarize_tasks,
)
from depmesh.tasks.tests.helpers import ALL_POLICIES, FULL_OUTPUT, queue, unrestricted_selection
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "runtime_settings", "storage_scope", "workspace_scope"]

pytestmark = pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")


@pytest.fixture
def status_order(workspace_scope: None) -> Iterator[None]:
    config = Config.model_validate(
        {
            "version": 3,
            "relations": {"docs": {"reverse_id": "docs_for"}},
            "statuses": {**STATUS_DEFINITIONS, "waived": "Skipped."},
            "policies": {
                "review": {"relation": "docs_for", **STATUS_FIELDS},
                "audit": {
                    "relation": "docs",
                    "statuses": ["pending", "failed", "passed", "waived"],
                    "processors": STATUS_FIELDS["processors"],
                },
            },
        }
    )
    validate_declarations(config).unwrap()
    with workspace.scope(construct_workspace(config)):
        yield


@pytest.fixture
def no_policies(workspace_scope: None) -> Iterator[None]:
    with workspace.scope(workspace.get().replace(policies={})):
        yield


class TestResolveTaskSelection:
    def test_no_selection_limits_policies_by_name_without_filesets(self, mocker: MockerFixture) -> None:
        cache = mocker.patch("depmesh.tasks.listing.fileset_cache")
        policies, selections = resolve_task_selection(
            selection=None,
            policy_names=[PolicyName("review")],
        ).unwrap()

        assert list(policies) == ["review"]
        assert selections == {"review": PolicyFileSelection(paths=None, match=EndpointMatch.target)}
        cache.get.assert_not_called()

    def test_empty_selections_participate_but_cannot_match(self, project: PathInput) -> None:
        (project / "changes.py").write_text("")
        policies, selections = resolve_task_selection(
            selection=TaskSelection(files=None, match=None), policy_names=()
        ).unwrap()

        assert list(policies) == ["documentation"]
        assert list(selections.items()) == [
            ("documentation", PolicyFileSelection(paths=None, match=EndpointMatch.either)),
            ("review", PolicyFileSelection(paths=frozenset(), match=EndpointMatch.target)),
            ("coverage", PolicyFileSelection(paths=frozenset(), match=EndpointMatch.source)),
        ]

    def test_configured_filesets_share_eligible_paths_without_discovering_pairs(
        self, project: PathInput, collected_output: CollectingEmitter
    ) -> None:
        # Discovering coverage pairs would require a nonempty module name.
        (project / "tests/.py").touch()
        (project / "changes.py").write_text(
            "from pathlib import Path\nPath('ran').touch(exist_ok=False)\n"
            "print('tests')\nprint('tests/a.py')\nprint('src/missing.py')"
        )
        review, coverage = PolicyName("review"), PolicyName("coverage")
        request = TaskSelection(files=None, match=None)

        policies, selections = resolve_task_selection(selection=request, policy_names=[coverage, review]).unwrap()

        paths = frozenset({ProjectPathId("@/src/missing.py"), ProjectPathId("@/tests/a.py")})
        assert list(policies) == [review, coverage]
        assert list(selections.items()) == [
            (review, PolicyFileSelection(paths=paths, match=EndpointMatch.target)),
            (coverage, PolicyFileSelection(paths=paths, match=EndpointMatch.source)),
        ]
        assert selections[review].paths is selections[coverage].paths
        assert collected_output.cells == []

    @pytest.mark.parametrize(
        "files",
        [
            FilesetExpression("readme"),
            FilesetExpression('readme | named_tests[module="absent"]'),
            frozenset({ProjectPathId("@/README.md")}),
        ],
    )
    def test_override_replaces_configured_files_before_evaluation_and_preserves_match_modes(
        self, files: TaskFiles
    ) -> None:
        request = TaskSelection(files=files, match=None)
        _, selections = resolve_task_selection(
            selection=request, policy_names=[PolicyName("review"), PolicyName("coverage")]
        ).unwrap()

        paths = frozenset({ProjectPathId("@/README.md")})
        assert selections == {
            "review": PolicyFileSelection(paths=paths, match=EndpointMatch.target),
            "coverage": PolicyFileSelection(paths=paths, match=EndpointMatch.source),
        }

    def test_syntax_error_reports_the_position_in_the_original_expression(self) -> None:
        request = TaskSelection(files=FilesetExpression("\n  @/src/*.py | )"), match=None)

        (error,) = resolve_task_selection(selection=request, policy_names=()).unwrap_err()

        assert isinstance(error, InvalidFilesetExpression)
        assert "line 2, column 16" in error.reason

    @pytest.mark.parametrize(
        "expression",
        [
            "code | named_tests & readme",
            "code | code",
            'code[unknown="x"]',
            '*[module="a"]',
            "code - named_tests[module=$M]",
            "@/../outside",
        ],
    )
    @pytest.mark.usefixtures("no_policies")
    def test_validates_the_expression_even_without_participating_policies(self, expression: str) -> None:
        request = TaskSelection(files=FilesetExpression(expression), match=None)

        result = resolve_task_selection(selection=request, policy_names=())

        assert result.is_err(InvalidFilesetExpression)
        assert not runtime_config.get().cache.root.exists()

    def test_uses_discovery_without_rendering_the_filesets_own_properties(self, project: PathInput) -> None:
        (project / "api.py").touch()
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {"all": {"files": "@/{**package}/api.py", "properties": {"package": "{package}"}}},
                "relations": {"docs": {"reverse_id": "docs_for"}},
                "statuses": STATUS_DEFINITIONS,
                "policies": {"review": {"relation": "docs", "files": "all", **STATUS_FIELDS}},
            }
        )
        validate_declarations(config).unwrap()

        with workspace.scope(construct_workspace(config)), fileset_cache.scope(FilesetCache()):
            _, selected = resolve_task_selection(
                selection=TaskSelection(files=None, match=None), policy_names=()
            ).unwrap()

        assert selected == {
            "review": PolicyFileSelection(paths=frozenset({ProjectPathId("@/api.py")}), match=EndpointMatch.either)
        }

    def test_runs_only_requested_filesets_in_order_until_first_failure(self, project: PathInput) -> None:
        script = (
            "import sys\n"
            "with open('runs', 'a') as log:\n    print(sys.argv[1], file=log)\n"
            "sys.exit(int(sys.argv[2]))"
        )
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {
                    name: {"command": [sys.executable, "-c", script, name, code]}
                    for name, code in (("unused", "0"), ("later", "0"), ("failed", "7"), ("first", "0"))
                },
                "relations": {"docs": {"reverse_id": "docs_for"}},
                "statuses": STATUS_DEFINITIONS,
                "policies": {
                    name: {"relation": "docs", "files": name, **STATUS_FIELDS} for name in ("first", "failed", "later")
                },
            }
        )
        validate_declarations(config).unwrap()
        with workspace.scope(construct_workspace(config)), fileset_cache.scope(FilesetCache()):
            result = resolve_task_selection(selection=TaskSelection(files=None, match=None), policy_names=())

        assert result.unwrap_err() == [FilesetCommandFailed(scope=("fileset `failed`",), returncode=7, stderr="")]
        assert (project / "runs").read_text().splitlines() == ["first", "failed"]

    def test_direct_fileset_runs_once_for_participants_and_overrides_policy_match_modes(
        self, project: PathInput
    ) -> None:
        (project / "changes.py").write_text("from pathlib import Path\nPath('ran').touch(exist_ok=False)\nprint('a')")
        request = TaskSelection(files=FilesetExpression("changes & @/a"), match=EndpointMatch.both)
        policies, selections = resolve_task_selection(
            selection=request, policy_names=[PolicyName("documentation"), PolicyName("review")]
        ).unwrap()

        assert list(policies) == ["documentation", "review"]
        expected = PolicyFileSelection(paths=frozenset({ProjectPathId("@/a")}), match=EndpointMatch.both)
        assert selections == {"documentation": expected, "review": expected}
        assert selections[PolicyName("documentation")].paths is selections[PolicyName("review")].paths

    @pytest.mark.usefixtures("no_policies")
    def test_skips_the_declared_fileset_when_no_policies_participate(self) -> None:
        request = TaskSelection(files=FilesetExpression("changes | code"), match=EndpointMatch.source)

        policies, selections = resolve_task_selection(selection=request, policy_names=()).unwrap()

        assert not policies
        assert selections == {}

    @pytest.mark.parametrize("expression", ["unknown", "changes | unknown"])
    @pytest.mark.usefixtures("no_policies")
    def test_fileset_must_be_declared_even_without_participating_policies(self, expression: str) -> None:
        request = TaskSelection(files=FilesetExpression(expression), match=EndpointMatch.source)

        result = resolve_task_selection(selection=request, policy_names=())

        assert result.unwrap_err() == [UnknownFilesetArgument(scope=("--fileset",), fileset=FilesetName("unknown"))]
        assert not runtime_config.get().cache.root.exists()


class TestSummarizeTasks:
    def test_counts_only_visible_current_tasks_in_declaration_order_without_changing_them(self) -> None:
        _, review, obsolete, _ = queue(
            ("hidden", "@/a", "@/doc"),
            ("review", "@/a", "@/doc"),
            ("coverage", "@/a", "@/test"),
            ("documentation", "@/a", "@/doc"),
        )
        seed_completed_result(review.id, " old ", "details")
        seed_completed_result(obsolete.id, "passed", "retained")
        deactivate_tasks(obsolete.id)
        before = read_tasks()

        assert list(summarize_tasks(selection=unrestricted_selection(), filters=TaskFilters()).unwrap().items()) == [
            ("documentation", {PENDING: 1}),
            ("review", {" old ": 1}),
            ("coverage", {}),
        ]
        filters = TaskFilters(statuses=frozenset({TaskStatus(" old ")}))
        assert summarize_tasks(selection=unrestricted_selection(), filters=filters).unwrap() == {
            "documentation": {},
            "review": {" old ": 1},
            "coverage": {},
        }
        assert read_tasks() == before

    def test_empty_fileset_retains_participants_without_opening_storage(self, project: PathInput) -> None:
        (project / "changes.py").write_text("")
        selection = resolve_task_selection(
            selection=TaskSelection(files=None, match=None),
            policy_names=[PolicyName("coverage")],
        ).unwrap()

        assert summarize_tasks(selection=selection, filters=TaskFilters()).unwrap() == {"coverage": {}}
        assert not runtime_config.get().cache.root.exists()

    def test_propagates_database_failure_without_returning_zero_counts(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        failure = TaskDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, "current_task_counts", return_value=Err([failure]))

        assert summarize_tasks(selection=unrestricted_selection(), filters=TaskFilters()).unwrap_err() == [failure]


class TestWithReports:
    def test_reads_only_completed_ids_and_preserves_empty_reports(self, mocker: MockerFixture) -> None:
        pending, empty, absent = queue(
            ("documentation", "@/a", "@/doc"),
            ("documentation", "@/b", "@/doc"),
            ("documentation", "@/c", "@/doc"),
        )
        seed_completed_result(empty.id, "passed", "")
        seed_completed_result(absent.id, "failed", None)
        details = storage.task_details(
            workspace.get().policies, filters=TaskFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()
        details.reverse()
        fetched = mocker.spy(storage, "task_reports")

        rows = _with_reports(details).unwrap()

        fetched.assert_called_once()
        assert set(fetched.call_args.args[0]) == {empty.id, absent.id}
        assert [(row.task_id, row.report) for row in rows] == [
            (absent.id, None),
            (empty.id, ""),
            (pending.id, None),
        ]

    @pytest.mark.parametrize("pending", [False, True])
    def test_skips_storage_without_completed_tasks(self, pending: bool, mocker: MockerFixture) -> None:
        if pending:
            queue(("documentation", "@/a", "@/doc"))
        details = storage.task_details(
            workspace.get().policies, filters=TaskFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()
        fetched = mocker.spy(storage, "task_reports")

        assert _with_reports(details).unwrap() == details
        fetched.assert_not_called()


class TestLoadPrecedenceGraph:
    def test_applies_configured_relation_directions_to_current_pairs(self) -> None:
        first, second, reverse_first, reverse_second = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/b", "@/c"),
            ("review", "@/a", "@/b"),
            ("review", "@/b", "@/c"),
        )
        matches = {TaskId(row.id) for row in (first, second, reverse_first, reverse_second)}

        graph = _load_precedence_graph(workspace.get().policies).unwrap()

        assert graph.frontier_ids(matches) == {first.id, reverse_second.id}

    def test_propagates_pair_read_failure(self, project: PathInput, mocker: MockerFixture) -> None:
        failure = TaskDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, "current_task_pairs", return_value=Err([failure]))

        assert _load_precedence_graph(workspace.get().policies).unwrap_err() == [failure]


class TestRestrictToFrontier:
    @pytest.mark.parametrize("single", [False, True])
    def test_skips_pair_reads_without_competing_tasks(self, single: bool, mocker: MockerFixture) -> None:
        if single:
            queue(("documentation", "@/a", "@/b"))
        policies = workspace.get().policies
        tasks = storage.task_details(
            policies, filters=TaskFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()
        fetched = mocker.spy(storage, "current_task_pairs")

        assert _restrict_to_frontier(tasks.copy(), policies).unwrap() == tasks
        fetched.assert_not_called()

    def test_preserves_input_order_of_ready_tasks(self) -> None:
        queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"), ("review", "@/d", "@/e"))
        policies = workspace.get().policies
        upstream, blocked, independent = storage.task_details(
            policies, filters=TaskFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()

        rows = _restrict_to_frontier([independent, blocked, upstream], policies).unwrap()

        assert rows == [independent, upstream]

    def test_propagates_pair_read_failure(self, project: PathInput, mocker: MockerFixture) -> None:
        queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"))
        policies = workspace.get().policies
        tasks = storage.task_details(
            policies, filters=TaskFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()
        failure = TaskDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, "current_task_pairs", return_value=Err([failure]))

        assert _restrict_to_frontier(tasks, policies).unwrap_err() == [failure]


class TestQuerySelectedTasks:
    def test_uses_the_resolved_paths_even_if_glob_matches_change(self, project: PathInput) -> None:
        selected, _ = queue(("review", "@/a", "@/README.md"), ("review", "@/b", "@/other.md"))
        selection = resolve_task_selection(
            selection=TaskSelection(files=FilesetExpression("@/*.md"), match=EndpointMatch.target),
            policy_names=(),
        ).unwrap()
        (project / "README.md").rename(project / "other.md")

        rows = query_selected_tasks(
            selection=selection, filters=TaskFilters(), scope=TaskQueryScope.current, **FULL_OUTPUT
        ).unwrap()

        assert [row.task_id for row in rows] == [selected.id]


class TestQueryTasks:
    def test_skips_reports_when_neither_ordering_nor_output_requires_them(self, mocker: MockerFixture) -> None:
        (task,) = queue(("review", "@/a", "@/doc"))
        seed_completed_result(task.id, "failed", "details")
        fetched = mocker.spy(storage, "task_reports")

        rows = query_tasks(
            **ALL_POLICIES,
            filters=TaskFilters(),
            scope=TaskQueryScope.current,
            fields=(TaskField.task_id,),
            order_by=(TaskField.source,),
            limit=None,
        ).unwrap()

        assert [row.task_id for row in rows] == [task.id]
        fetched.assert_not_called()

    @pytest.mark.parametrize("fields", [None, (TaskField.report,)])
    def test_fetches_output_reports_only_for_rows_left_after_ordering_and_limit(
        self, fields: tuple[TaskField, ...] | None, mocker: MockerFixture
    ) -> None:
        first, selected = queue(("review", "@/z", "@/doc"), ("review", "@/a", "@/doc"))
        seed_completed_result(first.id, "passed", "excluded")
        seed_completed_result(selected.id, "failed", "selected")
        fetched = mocker.spy(storage, "task_reports")

        rows = query_tasks(
            **ALL_POLICIES,
            filters=TaskFilters(),
            scope=TaskQueryScope.current,
            fields=fields,
            order_by=(TaskField.source,),
            limit=TaskLimit(1),
        ).unwrap()

        assert [(row.task_id, row.report) for row in rows] == [(selected.id, "selected")]
        fetched.assert_called_once()
        assert set(fetched.call_args.args[0]) == {selected.id}

    @pytest.mark.parametrize("fields", [(TaskField.task_id,), (TaskField.task_id, TaskField.report)])
    def test_reads_reports_for_ordering_once_after_frontier_selection_and_before_limit(
        self, fields: tuple[TaskField, ...], mocker: MockerFixture
    ) -> None:
        first, blocked, selected = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/b", "@/c"),
            ("documentation", "@/d", "@/e"),
        )
        seed_completed_result(first.id, "failed", "z")
        seed_completed_result(blocked.id, "failed", "")
        seed_completed_result(selected.id, "failed", "a")
        fetched = mocker.spy(storage, "task_reports")

        rows = query_tasks(
            **ALL_POLICIES,
            filters=TaskFilters(),
            scope=TaskQueryScope.frontier,
            fields=fields,
            order_by=(TaskField.status, TaskField.report),
            limit=TaskLimit(1),
        ).unwrap()

        assert [row.task_id for row in rows] == [selected.id]
        if TaskField.report in fields:
            assert rows[0].report == "a"
        fetched.assert_called_once()
        assert set(fetched.call_args.args[0]) == {first.id, selected.id}

    @pytest.mark.parametrize("order_by", [None, (TaskField.report,)])
    def test_report_read_failure_returns_no_partial_results(
        self, order_by: tuple[TaskField, ...] | None, project: PathInput, mocker: MockerFixture
    ) -> None:
        completed, _ = queue(("review", "@/a", "@/doc"), ("review", "@/b", "@/doc"))
        seed_completed_result(completed.id, "failed", "details")
        before = read_tasks()
        error = TaskDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, "task_reports", return_value=Err([error]))

        assert query_tasks(
            **ALL_POLICIES,
            filters=TaskFilters(),
            scope=TaskQueryScope.current,
            fields=None,
            order_by=order_by,
            limit=None,
        ).unwrap_err() == [error]
        assert read_tasks() == before

    def test_orders_numeric_ids_across_statuses(self) -> None:
        tasks = queue(*[("documentation", f"@/{index}", "@/doc") for index in range(10)])
        seed_completed_result(tasks[-1].id, "passed", None)

        rows = query_tasks(
            **ALL_POLICIES,
            filters=TaskFilters(),
            scope=TaskQueryScope.current,
            fields=None,
            order_by=(TaskField.task_id,),
            limit=None,
        ).unwrap()

        assert [row.task_id for row in rows] == [task.id for task in tasks]

    def test_orders_raw_reports_then_paths_with_processing_order_for_ties(self) -> None:
        removed, failed, passed, empty, upper, lower = queue(
            ("review", "@/A", "@/removed"),
            ("review", "@/a", "@/failed"),
            ("review", "@/a", "@/passed"),
            ("review", "@/z", "@/empty"),
            ("review", "@/z", "@/upper"),
            ("review", "@/a", "@/lower"),
        )
        seed_completed_result(removed.id, "old", None)
        seed_completed_result(failed.id, "failed", None)
        seed_completed_result(passed.id, "passed", None)
        seed_completed_result(empty.id, "passed", "")
        seed_completed_result(upper.id, "failed", "Z\nreport")
        seed_completed_result(lower.id, "passed", "a")
        before = read_tasks()

        rows = query_tasks(
            **ALL_POLICIES,
            filters=TaskFilters(),
            scope=TaskQueryScope.current,
            fields=None,
            order_by=(TaskField.report, TaskField.source),
            limit=None,
        ).unwrap()

        assert [row.task_id for row in rows] == [empty.id, upper.id, lower.id, removed.id, passed.id, failed.id]
        assert read_tasks() == before

    @pytest.mark.parametrize(
        ("field", "expected"),
        [
            (TaskField.relation, ["review", "documentation", "coverage"]),
            (TaskField.relation_description, ["coverage", "review", "documentation"]),
            (TaskField.policy_description, ["documentation", "review", "coverage"]),
        ],
    )
    def test_orders_by_active_context_for_both_relation_directions(
        self, field: TaskField, expected: list[str]
    ) -> None:
        queue(("review", "@/a", "@/doc"), ("coverage", "@/a", "@/test"), ("documentation", "@/a", "@/doc"))
        active = workspace.get()
        policies = dict(active.policies)
        docs = PolicyName("documentation")
        policies[docs] = policies[docs].replace(description=PolicyDescription("Check the docs."))

        with workspace.scope(active.replace(policies=policies)):
            rows = query_tasks(
                **ALL_POLICIES,
                filters=TaskFilters(),
                scope=TaskQueryScope.current,
                fields=None,
                order_by=(field,),
                limit=None,
            ).unwrap()

        assert [row.policy for row in rows] == expected

    def test_limits_only_after_ordering_ready_pending_tasks(self) -> None:
        _, _, selected = queue(
            ("documentation", "@/z", "@/a"),
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/x", "@/y"),
        )

        rows = query_tasks(
            **ALL_POLICIES,
            filters=TaskFilters(statuses=frozenset({PENDING})),
            scope=TaskQueryScope.frontier,
            fields=None,
            order_by=(TaskField.source,),
            limit=TaskLimit(1),
        ).unwrap()

        assert [row.task_id for row in rows] == [selected.id]

    def test_obsolete_pending_matches_use_last_update_then_id_before_the_limit(self) -> None:
        reset, first, second = queue(
            ("review", "@/a", "@/doc"), ("review", "@/b", "@/doc"), ("review", "@/c", "@/doc")
        )
        seed_completed_result(reset.id, "failed", "details")
        storage.update_results({TaskId(reset.id): (PENDING, None)}).unwrap()
        deactivate_tasks(reset.id, second.id)
        deactivate_tasks(first.id)

        rows = query_tasks(
            **ALL_POLICIES,
            filters=TaskFilters(statuses=frozenset({PENDING})),
            scope=TaskQueryScope.obsolete,
            fields=None,
            order_by=None,
            limit=TaskLimit(2),
        ).unwrap()

        assert [row.task_id for row in rows] == [first.id, second.id]

    @pytest.mark.parametrize("order_by", [None, (TaskField.status,)])
    def test_orders_only_visible_obsolete_results_before_limiting(
        self, order_by: tuple[TaskField, ...] | None
    ) -> None:
        hidden, removed, failed, passed, _ = queue(
            ("hidden", "@/a", "@/doc"),
            ("documentation", "@/a", "@/doc"),
            ("review", "@/a", "@/doc"),
            ("coverage", "@/a", "@/test"),
            ("coverage", "@/b", "@/test"),
        )
        obsolete = [hidden, removed, failed, passed]
        for row, status in zip(obsolete, ["passed", " old ", "failed", "passed"], strict=True):
            seed_completed_result(row.id, status, row.policy)
        deactivate_tasks(*(row.id for row in obsolete))
        before = read_tasks()

        rows = query_tasks(
            **ALL_POLICIES,
            filters=TaskFilters(),
            scope=TaskQueryScope.obsolete,
            fields=None,
            order_by=order_by,
            limit=None,
        ).unwrap()

        expected = [passed, failed, removed] if order_by is None else [removed, failed, passed]
        assert [row.task_id for row in rows] == [task.id for task in expected]
        assert {row.task_id: (row.status, row.report) for row in rows} == {
            passed.id: ("passed", "coverage"),
            failed.id: ("failed", "review"),
            removed.id: (" old ", "documentation"),
        }
        limited = query_tasks(
            **ALL_POLICIES,
            filters=TaskFilters(),
            scope=TaskQueryScope.obsolete,
            fields=None,
            order_by=order_by,
            limit=TaskLimit(1),
        ).unwrap()
        assert limited == rows[:1]
        assert read_tasks() == before

    @pytest.mark.parametrize(
        ("scope", "order_by"),
        [(TaskQueryScope.frontier, None), (TaskQueryScope.current, (TaskField.source,))],
    )
    def test_pending_fileset_limit_follows_frontier_selection_or_explicit_ordering(
        self, scope: TaskQueryScope, order_by: tuple[TaskField, ...] | None
    ) -> None:
        _, upstream = queue(("documentation", "@/b", "@/c"), ("documentation", "@/a", "@/b"))

        rows = query_tasks(
            selection=TaskSelection(files=FilesetExpression("@/b"), match=EndpointMatch.either),
            policy_names=(),
            filters=TaskFilters(statuses=frozenset({PENDING})),
            scope=scope,
            fields=None,
            order_by=order_by,
            limit=TaskLimit(1),
        ).unwrap()

        assert [row.task_id for row in rows] == [upstream.id]

    @pytest.mark.parametrize("statuses", [frozenset(), frozenset({PENDING, TaskStatus("passed")})])
    def test_fetches_fileset_matches_before_ranking_across_policies_and_limiting(
        self, project: PathInput, mocker: MockerFixture, statuses: frozenset[TaskStatus]
    ) -> None:
        _, docs, review, coverage = queue(
            ("coverage", "@/src/b.py", "@/tests/b.py"),
            ("documentation", "@/src/b.py", "@/README.md"),
            ("review", "@/src/a.py", "@/README.md"),
            ("coverage", "@/src/a.py", "@/tests/a.py"),
        )
        seed_completed_result(coverage.id, "passed", "details")
        (project / "changes.py").write_text('print("src/a.py")\nprint("README.md")')
        fetched = mocker.spy(storage, "task_details")

        rows = query_tasks(
            selection=TaskSelection(files=FilesetExpression("changes"), match=None),
            policy_names=(),
            filters=TaskFilters(statuses=statuses),
            scope=TaskQueryScope.current,
            fields=None,
            order_by=None,
            limit=TaskLimit(2),
        ).unwrap()

        assert sorted(row.task_id for row in fetched.spy_return.unwrap()) == sorted([docs.id, review.id, coverage.id])
        assert [row.task_id for row in rows] == [coverage.id, docs.id]

    def test_selects_configured_policies_without_running_filesets_or_discovering_pairs(
        self, collected_output: CollectingEmitter, mocker: MockerFixture
    ) -> None:
        enumerate_files = mocker.patch("depmesh.filesets.selections.glob.enumerate_project_files")
        before = queue(
            ("hidden", "@/src/a.py", "@/README.md"),
            ("coverage", "@/src/a.py", "@/tests/a.py"),
            ("review", "@/src/a.py", "@/README.md"),
            ("documentation", "@/src/a.py", "@/README.md"),
        )

        assert [
            row.task_id
            for row in query_tasks(
                **ALL_POLICIES, filters=TaskFilters(), scope=TaskQueryScope.current, **FULL_OUTPUT
            ).unwrap()
        ] == [row.id for row in before[1:]]
        selected = query_tasks(
            selection=None,
            policy_names=[PolicyName("review")],
            filters=TaskFilters(),
            scope=TaskQueryScope.current,
            **FULL_OUTPUT,
        ).unwrap()
        assert [row.task_id for row in selected] == [before[2].id]
        assert (
            query_tasks(
                **ALL_POLICIES,
                filters=TaskFilters(task_ids=frozenset({TaskId(before[0].id)})),
                scope=TaskQueryScope.current,
                **FULL_OUTPUT,
            ).unwrap()
            == []
        )
        enumerate_files.assert_not_called()
        assert read_tasks() == before
        assert not collected_output.cells

    def test_orders_by_configured_status_position_then_time_and_id(self, status_order: None) -> None:
        assessments = [
            ("review", "passed"),
            ("audit", "old_z"),
            ("audit", "pending"),
            ("review", "pending"),
            ("review", "failed"),
            ("audit", "passed"),
            ("review", "old_a"),
            ("audit", "waived"),
        ]
        pending = queue(*[(name, f"@/{index}", "@/doc") for index, (name, _) in enumerate(assessments)])
        for row, (_, status) in zip(pending, assessments, strict=True):
            if status != PENDING:
                seed_completed_result(row.id, status, None)
        before = read_tasks()

        rows = query_tasks(**ALL_POLICIES, filters=TaskFilters(), scope=TaskQueryScope.current, **FULL_OUTPUT).unwrap()

        assert [(row.policy, row.status) for row in rows] == [
            ("audit", "pending"),
            ("review", "passed"),
            ("review", "failed"),
            ("review", "pending"),
            ("audit", "passed"),
            ("audit", "waived"),
            ("audit", "old_z"),
            ("review", "old_a"),
        ]
        assert (
            query_tasks(
                **ALL_POLICIES,
                filters=TaskFilters(),
                scope=TaskQueryScope.current,
                fields=None,
                order_by=None,
                limit=TaskLimit(2),
            ).unwrap()
            == rows[:2]
        )
        assert read_tasks() == before

    @pytest.mark.parametrize("explicit", [True, False], ids=["status-filter", "only-pending-match"])
    @pytest.mark.parametrize("order_by", [None, (TaskField.target,)])
    def test_pending_matches_keep_fifo_across_status_positions_before_limit(
        self, status_order: None, explicit: bool, order_by: tuple[TaskField, ...] | None
    ) -> None:
        pending = queue(("review", "@/a", "@/doc"), ("audit", "@/a", "@/doc"), ("review", "@/b", "@/doc"))
        seed_completed_result(pending[2].id, "passed", None)
        filters = (
            TaskFilters(statuses=frozenset({PENDING}))
            if explicit
            else TaskFilters(sources=frozenset({ProjectPathId("@/a")}))
        )

        rows = query_tasks(
            **ALL_POLICIES,
            filters=filters,
            scope=TaskQueryScope.current,
            fields=None,
            order_by=order_by,
            limit=TaskLimit(1),
        ).unwrap()

        assert [row.task_id for row in rows] == [pending[0].id]

    @pytest.mark.parametrize("bridge", ["current", "obsolete", "hidden", "absent"])
    def test_pending_frontier_follows_only_visible_current_bridges(self, bridge: str) -> None:
        downstream, upstream = queue(("documentation", "@/c", "@/d"), ("documentation", "@/a", "@/b"))
        if bridge != "absent":
            policy = "hidden" if bridge == "hidden" else "documentation"
            *_, middle = queue((policy, "@/b", "@/c"))
            seed_completed_result(middle.id, "passed", "details")
            if bridge == "obsolete":
                deactivate_tasks(middle.id)
        before = read_tasks()
        filters = TaskFilters(statuses=frozenset({PENDING}))

        rows = query_tasks(**ALL_POLICIES, filters=filters, scope=TaskQueryScope.frontier, **FULL_OUTPUT).unwrap()
        limited = query_tasks(
            **ALL_POLICIES,
            filters=filters,
            scope=TaskQueryScope.frontier,
            fields=None,
            order_by=None,
            limit=TaskLimit(1),
        ).unwrap()

        expected = [upstream.id] if bridge == "current" else [downstream.id, upstream.id]
        assert [row.task_id for row in rows] == expected
        assert limited == rows[:1]
        assert read_tasks() == before

    def test_frontier_preserves_paths_through_pairs_excluded_by_fileset(self, project: PathInput) -> None:
        _, selected, _, _ = queue(
            ("coverage", "@/x", "@/a"),
            ("coverage", "@/a", "@/b"),
            ("coverage", "@/b", "@/c"),
            ("coverage", "@/c", "@/d"),
        )
        (project / "changes.py").write_text("print('a')\nprint('c')")

        rows = query_tasks(
            selection=TaskSelection(files=FilesetExpression("changes"), match=None),
            policy_names=[PolicyName("coverage")],
            filters=TaskFilters(),
            scope=TaskQueryScope.frontier,
            **FULL_OUTPUT,
        ).unwrap()

        assert [row.task_id for row in rows] == [selected.id]

    def test_frontier_preserves_paths_through_policies_excluded_by_name(self) -> None:
        docs, review, coverage = map(PolicyName, ("documentation", "review", "coverage"))
        active = workspace.get()
        policies = dict(active.policies)
        policies[review] = policies[review].replace(prerequisites=(docs,))
        policies[coverage] = policies[coverage].replace(prerequisites=(review,))
        first, _, _ = queue((docs, "@/a", "@/b"), (review, "@/b", "@/c"), (coverage, "@/c", "@/d"))

        with workspace.scope(active.replace(policies=policies)):
            rows = query_tasks(
                selection=None,
                policy_names=[docs, coverage],
                filters=TaskFilters(),
                scope=TaskQueryScope.frontier,
                **FULL_OUTPUT,
            ).unwrap()

        assert [row.task_id for row in rows] == [first.id]

    def test_pending_only_frontier_keeps_fifo_when_a_blocked_task_has_a_result(self, status_order: None) -> None:
        oldest, newer, blocked = queue(("review", "@/a", "@/b"), ("audit", "@/x", "@/y"), ("review", "@/z", "@/a"))
        seed_completed_result(blocked.id, "passed", None)

        rows = query_tasks(
            **ALL_POLICIES, filters=TaskFilters(), scope=TaskQueryScope.frontier, **FULL_OUTPUT
        ).unwrap()

        assert [row.task_id for row in rows] == [oldest.id, newer.id]

    def test_frontier_read_failure_returns_no_partial_results(self, project: PathInput, mocker: MockerFixture) -> None:
        before = queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"))
        failure = TaskDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, "current_task_pairs", return_value=Err([failure]))

        assert query_tasks(
            **ALL_POLICIES, filters=TaskFilters(), scope=TaskQueryScope.frontier, **FULL_OUTPUT
        ).unwrap_err() == [failure]
        assert read_tasks() == before

    @pytest.mark.usefixtures("no_policies")
    def test_empty_policy_selection_leaves_cache_untouched(self) -> None:
        tasks = query_tasks(
            **ALL_POLICIES, filters=TaskFilters(), scope=TaskQueryScope.current, **FULL_OUTPUT
        ).unwrap()

        assert tasks == []
        assert not runtime_config.get().cache.root.exists()

    def test_unknown_policy_fails_before_storage(self) -> None:
        unknown = PolicyName("unknown")
        errors = query_tasks(
            selection=None,
            policy_names=[unknown],
            filters=TaskFilters(),
            scope=TaskQueryScope.current,
            **FULL_OUTPUT,
        ).unwrap_err()

        assert errors == [UnknownPolicy(policy=unknown)]
        assert not runtime_config.get().cache.root.exists()

    def test_rejects_an_undeclared_fileset_before_storage(self) -> None:
        missing = FilesetName("missing")
        result = query_tasks(
            selection=TaskSelection(files=FilesetExpression(missing), match=None),
            policy_names=[PolicyName("review")],
            filters=TaskFilters(),
            scope=TaskQueryScope.current,
            **FULL_OUTPUT,
        )

        assert result.unwrap_err() == [UnknownFilesetArgument(scope=("--fileset",), fileset=missing)]
        assert not runtime_config.get().cache.root.exists()

    def test_fileset_failure_precedes_opening_storage(self, project: PathInput) -> None:
        (project / "changes.py").write_text("raise SystemExit(7)")
        result = query_tasks(
            selection=TaskSelection(files=FilesetExpression("changes"), match=None),
            policy_names=(),
            filters=TaskFilters(),
            scope=TaskQueryScope.current,
            **FULL_OUTPUT,
        )

        assert result.unwrap_err() == [
            FilesetCommandFailed(scope=("fileset expression", "fileset `changes`"), returncode=7, stderr="")
        ]
        assert not runtime_config.get().cache.root.exists()

    def test_propagates_database_failure(self, project: PathInput, mocker: MockerFixture) -> None:
        failure = TaskDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, "task_details", return_value=Err([failure]))

        assert query_tasks(
            **ALL_POLICIES, filters=TaskFilters(), scope=TaskQueryScope.current, **FULL_OUTPUT
        ).unwrap_err() == [failure]


class TestLoadProcessingState:
    def test_removed_status_blocks_processing_even_off_the_frontier_but_remains_queryable(self) -> None:
        first, removed = queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"))
        seed_completed_result(removed.id, " Old ", "Retained.")
        before = read_tasks()

        errors = load_processing_state(selection=unrestricted_selection()).unwrap_err()

        assert errors == [StatusNotAllowed(policy=PolicyName("documentation"), status=TaskStatus(" Old "))]
        rows = query_tasks(**ALL_POLICIES, filters=TaskFilters(), scope=TaskQueryScope.current, **FULL_OUTPUT).unwrap()
        assert [(row.task_id, row.status, row.report) for row in rows] == [
            (first.id, "pending", None),
            (removed.id, " Old ", "Retained."),
        ]
        assert read_tasks() == before

    def test_status_available_only_to_another_policy_prevents_processing(self, status_order: None) -> None:
        (task,) = queue(("review", "@/a", "@/b"))
        seed_completed_result(task.id, "waived", "Retained.")
        before = read_tasks()

        errors = load_processing_state(selection=unrestricted_selection()).unwrap_err()

        assert errors == [StatusNotAllowed(policy=PolicyName("review"), status=TaskStatus("waived"))]
        assert read_tasks() == before

    def test_removed_status_outside_the_selection_does_not_prevent_processing(self, mocker: MockerFixture) -> None:
        first, removed = queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"))
        seed_completed_result(removed.id, "old", "Historical.")
        selection = resolve_task_selection(
            selection=TaskSelection(files=frozenset({ProjectPathId("@/a")}), match=None),
            policy_names=(),
        ).unwrap()
        pairs = mocker.spy(storage, "current_task_pairs")

        state = load_processing_state(selection=selection).unwrap()

        assert [row.task_id for row, _ in processing_frontier(state).unwrap().ready] == [first.id]
        pairs.assert_not_called()

    @pytest.mark.parametrize("operation", ["task_details", "current_task_pairs"])
    def test_read_failure_returns_no_partial_state(
        self, project: PathInput, mocker: MockerFixture, operation: str
    ) -> None:
        before = queue(("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"))
        failure = TaskDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, operation, return_value=Err([failure]))

        assert load_processing_state(selection=unrestricted_selection()).unwrap_err() == [failure]
        assert read_tasks() == before


class TestProcessingFrontier:
    @pytest.fixture(autouse=True)
    def processor_marker(self, workspace_scope: None, project: PathInput) -> Iterator[Path]:
        marker = project / "processor-ran"
        active = workspace.get()
        policies = dict(active.policies)
        policies[PolicyName("documentation")] = PolicyDefinition.model_validate(
            {
                "relation": "docs",
                "statuses": ["failed", "pending", "decision", "passed"],
                "processors": {
                    "review": {
                        "kind": "command",
                        "input": ["pending", "failed"],
                        "output": ["passed", "decision", "failed"],
                        "command": [sys.executable, "-c", f"from pathlib import Path\nPath({str(marker)!r}).touch()"],
                    },
                    "decide": {
                        "kind": "action_request",
                        "input": ["decision"],
                        "output": ["passed", "pending"],
                        "text": "Assess {report}",
                    },
                },
            }
        )
        statuses = {**active.statuses, TaskStatus("decision"): StatusDescription("Needs a decision.")}
        with workspace.scope(active.replace(policies=policies, statuses=statuses)):
            yield marker

    def test_action_request_blocks_successors_but_keeps_independent_work_on_the_frontier(
        self, processor_marker: Path, mocker: MockerFixture
    ) -> None:
        request, _, blocked, pending, review, done = queue(
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/b", "@/c"),
            ("documentation", "@/b", "@/d"),
            ("documentation", "@/e", "@/f"),
            ("documentation", "@/g", "@/h"),
            ("review", "@/g", "@/h"),
        )
        seed_completed_result(request.id, "decision", "")
        seed_completed_result(blocked.id, "decision", "Wait.")
        seed_completed_result(review.id, "failed", " Review.\nDetails. ")
        seed_completed_result(done.id, "failed", "No processor for this policy.")
        before = read_tasks()
        fetched = mocker.spy(storage, "task_reports")

        state = load_processing_state(selection=unrestricted_selection()).unwrap()
        fetched.assert_not_called()
        listing = processing_frontier(state).unwrap()

        assert (listing.selected, listing.unresolved) == (6, 5)
        assert [(row.task_id, row.status, row.report, processor.kind) for row, processor in listing.ready] == [
            (review.id, "failed", " Review.\nDetails. ", "command"),
            (pending.id, "pending", None, "command"),
            (request.id, "decision", "", "action_request"),
        ]
        assert processing_frontier(state).unwrap() == listing
        fetched.assert_called_once()
        assert set(fetched.call_args.args[0]) == {review.id, request.id}
        assert not processor_marker.exists()
        assert read_tasks() == before

    @pytest.mark.parametrize("replacement", [None, TaskReport("Updated.")])
    def test_only_a_changed_report_moves_a_retried_result_after_its_peer(
        self, replacement: TaskReport | None, mocker: MockerFixture
    ) -> None:
        first, second = queue(("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"))
        storage.update_results(
            {
                TaskId(first.id): (TaskStatus("failed"), TaskReport("Original.")),
                TaskId(second.id): (TaskStatus("failed"), TaskReport("Retained.")),
            }
        ).unwrap()
        state = load_processing_state(selection=unrestricted_selection()).unwrap()
        (retry, _), _ = processing_frontier(state).unwrap().ready
        assert retry.task_id == first.id
        reports = mocker.spy(storage, "task_reports")
        before = read_tasks()

        apply_decisions([retry], {retry.task_id: (retry.status, replacement)}, state=state, verify_files=True).unwrap()

        ready = processing_frontier(state).unwrap().ready
        expected = [(first.id, "Original."), (second.id, "Retained.")]
        if replacement is not None:
            expected = [(second.id, "Retained."), (first.id, replacement)]
        else:
            assert read_tasks() == before
        assert [(row.task_id, row.report) for row, _ in ready] == expected
        assert [(row.id, row.report) for row in read_tasks()] == expected
        reports.assert_not_called()

    def test_predecessor_without_a_processor_blocks_an_unfiltered_query_but_allows_processing(self) -> None:
        first, next_task = queue(("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"))
        seed_completed_result(first.id, "passed", "Done.")

        ordinary = query_tasks(
            **ALL_POLICIES, filters=TaskFilters(), scope=TaskQueryScope.frontier, **FULL_OUTPUT
        ).unwrap()
        assert [row.task_id for row in ordinary] == [first.id]
        state = load_processing_state(selection=unrestricted_selection()).unwrap()
        ((ready, processor),) = processing_frontier(state).unwrap().ready
        assert (ready.task_id, processor.kind) == (next_task.id, "command")

    def test_pending_only_frontier_keeps_queue_order_after_removing_a_blocked_result(self) -> None:
        oldest, newer, blocked = queue(
            ("review", "@/a", "@/b"), ("documentation", "@/x", "@/y"), ("documentation", "@/y", "@/z")
        )
        seed_completed_result(blocked.id, "failed", "Blocked.")

        state = load_processing_state(selection=unrestricted_selection()).unwrap()
        rows = processing_frontier(state).unwrap().ready

        assert [(row.task_id, processor.kind) for row, processor in rows] == [
            (oldest.id, "action_request"),
            (newer.id, "command"),
        ]

    def test_direct_selection_retains_precedence_through_completed_and_excluded_tasks(self) -> None:
        _, selected, final, _, _ = queue(
            ("documentation", "@/x", "@/a"),
            ("documentation", "@/a", "@/b"),
            ("documentation", "@/b", "@/c"),
            ("documentation", "@/c", "@/d"),
            ("documentation", "@/d", "@/e"),
        )
        seed_completed_result(final.id, "passed", None)
        selection = TaskSelection(files=frozenset({ProjectPathId("@/b"), ProjectPathId("@/e")}), match=None)

        resolved = resolve_task_selection(selection=selection, policy_names=()).unwrap()
        state = load_processing_state(selection=resolved).unwrap()
        listing = processing_frontier(state).unwrap()

        assert (listing.selected, listing.unresolved) == (3, 2)
        assert [row.task_id for row, _ in listing.ready] == [selected.id]

    def test_applies_configured_selection_and_filters_to_stored_endpoints_after_a_file_change(
        self, project: PathInput
    ) -> None:
        _, _, selected, _ = queue(
            ("coverage", "@/a", "@/test"),
            ("documentation", "@/a", "@/doc"),
            ("review", "@/a", "@/doc"),
            ("review", "@/a", "@/other"),
        )
        (project / "doc").touch()
        (project / "changes.py").write_text("print('a')\nprint('doc')")
        selection = resolve_task_selection(
            selection=TaskSelection(files=None, match=None),
            policy_names=[PolicyName("review")],
        ).unwrap()

        state = load_processing_state(selection=selection).unwrap()
        rows = processing_frontier(state).unwrap().ready

        ((task, processor),) = rows
        assert task.task_id == selected.id
        assert isinstance(processor, ActionRequestConfig)
        assert (task.source, task.target, task.target_state) == ("@/a", "@/doc", FileState.missing)

    def test_ignores_hidden_and_obsolete_work_when_no_selected_status_has_a_processor(self) -> None:
        final, obsolete, _ = queue(
            ("documentation", "@/a", "@/b"), ("documentation", "@/b", "@/c"), ("hidden", "@/a", "@/b")
        )
        seed_completed_result(final.id, "passed", "Done.")
        deactivate_tasks(obsolete.id)
        before = read_tasks()

        state = load_processing_state(selection=unrestricted_selection()).unwrap()
        listing = processing_frontier(state).unwrap()

        assert (listing.selected, listing.unresolved, listing.ready) == (1, 0, [])
        assert read_tasks() == before

    def test_empty_selection_leaves_the_cache_untouched(self) -> None:
        selection = TaskSelection(files=frozenset(), match=None)

        resolved = resolve_task_selection(selection=selection, policy_names=()).unwrap()
        state = load_processing_state(selection=resolved).unwrap()
        listing = processing_frontier(state).unwrap()

        assert (listing.selected, listing.unresolved, listing.ready) == (0, 0, [])
        assert not runtime_config.get().cache.root.exists()

    @pytest.mark.parametrize("operation", ["task_order_times", "task_reports"])
    def test_read_failure_returns_no_partial_results(
        self, project: PathInput, mocker: MockerFixture, operation: str
    ) -> None:
        first, _ = queue(("documentation", "@/a", "@/b"), ("documentation", "@/c", "@/d"))
        seed_completed_result(first.id, "failed", "Retained.")
        before = read_tasks()
        state = load_processing_state(selection=unrestricted_selection()).unwrap()
        failure = TaskDatabaseError(path=project / "db.sqlite3", reason="unreadable")
        mocker.patch.object(storage, operation, return_value=Err([failure]))

        assert processing_frontier(state).unwrap_err() == [failure]
        assert read_tasks() == before


class TestDeleteTasks:
    @pytest.mark.parametrize("obsolete", [False, True])
    def test_ignores_hidden_missing_and_wrong_scope_ids_without_changing_survivors(self, obsolete: bool) -> None:
        current, previous, hidden, hidden_previous, _ = queue(
            ("review", "@/a", "@/doc"),
            ("review", "@/b", "@/doc"),
            ("hidden", "@/a", "@/doc"),
            ("hidden", "@/b", "@/doc"),
            ("documentation", "@/b", "@/doc"),
        )
        for task in (previous, hidden_previous):
            seed_completed_result(task.id, "retired", "retained")
        inactive = [TaskId(previous.id), TaskId(hidden_previous.id)]
        deactivate_tasks(*inactive)
        before = read_tasks()
        ids = frozenset([TaskId(current.id), TaskId(hidden.id), TaskId(10**30), *inactive])
        filters = TaskFilters(task_ids=ids)
        selected = previous if obsolete else current

        for expected in [1, 0]:
            assert delete_tasks(**ALL_POLICIES, filters=filters, obsolete=obsolete).unwrap() == expected
            assert read_tasks() == [row for row in before if row.id != selected.id]

    def test_combines_policy_filters_and_endpoint_matching_with_stored_filters(self, project: PathInput) -> None:
        _, selected, _, _ = queue(
            ("review", "@/a", "@/doc"),
            ("documentation", "@/a", "@/doc"),
            ("documentation", "@/b", "@/doc"),
            ("coverage", "@/a", "@/test"),
        )
        before = read_tasks()
        (project / "changes.py").write_text("print('a')")
        filters = TaskFilters(sources=frozenset({ProjectPathId("@/a")}))

        count = delete_tasks(
            selection=TaskSelection(files=FilesetExpression("changes"), match=None),
            policy_names=[PolicyName("documentation"), PolicyName("review")],
            filters=filters,
            obsolete=False,
        ).unwrap()

        assert count == 1
        assert read_tasks() == [row for row in before if row.id != selected.id]

    def test_empty_selection_matches_nothing_without_opening_storage(self, project: PathInput) -> None:
        (project / "changes.py").touch()
        assert (
            delete_tasks(
                selection=TaskSelection(files=FilesetExpression("changes"), match=None),
                policy_names=(),
                filters=TaskFilters(),
                obsolete=False,
            ).unwrap()
            == 0
        )

        assert not runtime_config.get().cache.root.exists()

    def test_fileset_failure_leaves_tasks_of_every_policy_intact(self, project: PathInput) -> None:
        before = queue(("documentation", "@/a", "@/doc"), ("review", "@/a", "@/doc"))
        (project / "changes.py").write_text("raise SystemExit(7)")

        result = delete_tasks(
            selection=TaskSelection(files=FilesetExpression("changes"), match=None),
            policy_names=(),
            filters=TaskFilters(),
            obsolete=False,
        )

        assert result.is_err(FilesetCommandFailed)
        assert read_tasks() == before

    def test_failed_write_returns_no_count(self, project: PathInput, mocker: MockerFixture) -> None:
        before = queue(("documentation", "@/a", "@/doc"))
        failure = TaskDatabaseError(path=project / "db.sqlite3", reason="write failed")
        mocker.patch.object(storage, "delete_tasks", return_value=Err([failure]))

        assert delete_tasks(**ALL_POLICIES, filters=TaskFilters(), obsolete=False).unwrap_err() == [failure]
        assert read_tasks() == before


class TestDeleteUnconfiguredTasks:
    def test_keeps_tasks_of_configured_policies_even_when_their_stored_status_was_removed(self) -> None:
        hidden, configured, _ = queue(
            ("hidden", "@/a", "@/doc"), ("review", "@/a", "@/doc"), ("coverage", "@/b", "@/test")
        )
        seed_completed_result(configured.id, "retired", "details")
        before = read_tasks()

        assert delete_unconfigured_tasks().unwrap() == 1
        assert read_tasks() == [row for row in before if row.id != hidden.id]

    def test_removes_every_task_when_no_policies_are_configured(self) -> None:
        queue(("review", "@/a", "@/doc"), ("coverage", "@/b", "@/test"))

        with workspace.scope(construct_workspace(Config(version=3))):
            assert delete_unconfigured_tasks().unwrap() == 2
        assert read_tasks() == []


class TestSelectTasks:
    @pytest.mark.parametrize(
        "selection",
        [
            TaskSelection(files=FilesetExpression("@/src/a.py"), match=EndpointMatch.source),
            TaskSelection(files=frozenset({ProjectPathId("@/src/a.py")}), match=EndpointMatch.source),
        ],
    )
    @pytest.mark.parametrize("obsolete", [False, True])
    def test_limits_pending_reads_in_storage_after_filtering_by_file(
        self, selection: TaskSelection, obsolete: bool, mocker: MockerFixture
    ) -> None:
        tasks = queue(
            ("review", "@/other/a.py", "@/README.md"),
            ("review", "@/src/a.py", "@/README.md"),
            ("coverage", "@/src/a.py", "@/tests/a.py"),
        )
        if obsolete:
            deactivate_tasks(*(task.id for task in tasks))
        before = read_tasks()
        fetched = mocker.spy(storage, "task_details")

        rows = _select_tasks(
            selection=resolve_task_selection(selection=selection, policy_names=()).unwrap(),
            filters=TaskFilters(statuses=frozenset({PENDING})),
            storage_limit=TaskLimit(1),
            obsolete=obsolete,
        ).unwrap()

        assert [row.task_id for row in rows] == [tasks[1].id]
        assert fetched.spy_return.unwrap() == rows
        assert read_tasks() == before

    def test_pending_filter_cannot_match_an_obsolete_result(self) -> None:
        _, obsolete = queue(("review", "@/a", "@/doc"), ("review", "@/b", "@/doc"))
        seed_completed_result(obsolete.id, "passed", None)
        deactivate_tasks(obsolete.id)
        before = read_tasks()

        rows = _select_tasks(
            selection=unrestricted_selection(),
            filters=TaskFilters(statuses=frozenset({PENDING})),
            storage_limit=TaskLimit(1),
            obsolete=True,
        ).unwrap()

        assert rows == []
        assert read_tasks() == before

    @pytest.mark.parametrize(
        ("paths", "expected"),
        [
            ([], ["documentation"]),
            (["src/a.py"], ["coverage", "documentation"]),
            (["README.md"], ["review", "documentation"]),
        ],
    )
    def test_filters_stored_endpoints_with_each_configured_match_mode(
        self, project: PathInput, paths: list[str], expected: list[str]
    ) -> None:
        before = queue(
            ("review", "@/src/a.py", "@/README.md"),
            ("coverage", "@/src/a.py", "@/tests/a.py"),
            ("documentation", "@/src/a.py", "@/README.md"),
        )
        (project / "changes.py").write_text("\n".join(f"print({path!r})" for path in paths))

        result = _select_tasks(
            selection=resolve_task_selection(
                selection=TaskSelection(files=None, match=None), policy_names=()
            ).unwrap(),
            filters=TaskFilters(statuses=frozenset({PENDING})),
            storage_limit=None,
            obsolete=False,
        ).unwrap()

        assert [row.policy for row in result] == expected
        assert read_tasks() == before

    @pytest.mark.parametrize("request_selection", [None, TaskSelection(files=None, match=None)])
    @pytest.mark.parametrize("pending_only", [True, False])
    def test_limits_unrestricted_reads_only_for_a_pending_filter(
        self, request_selection: TaskSelection | None, pending_only: bool
    ) -> None:
        first, second = queue(("documentation", "@/a", "@/doc"), ("documentation", "@/b", "@/doc"))
        filters = TaskFilters(statuses=frozenset({PENDING})) if pending_only else TaskFilters()

        selection = resolve_task_selection(
            selection=request_selection,
            policy_names=[PolicyName("documentation")],
        ).unwrap()
        rows = _select_tasks(selection=selection, filters=filters, storage_limit=TaskLimit(1), obsolete=False).unwrap()

        assert [row.task_id for row in rows] == ([first.id] if pending_only else [first.id, second.id])
