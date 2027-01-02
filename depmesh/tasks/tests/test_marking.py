from collections.abc import Iterator

import pytest
from llm_tool_cli.config.project import project_config
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.core.result import Err
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectConfigPath, ProjectPathId
from llm_tool_cli.runtime import runtime_config
from pytest_mock import MockerFixture

from depmesh import storage
from depmesh.domain.entities import FilesetName, FileState
from depmesh.filesets import GlobSelection
from depmesh.filesets.errors import FilesetCommandFailed, UnknownFilesetArgument
from depmesh.policies.entities import (
    PENDING,
    ActionRequest,
    ActionRequestId,
    EndpointMatch,
    FilesetExpression,
    PolicyDefinition,
    PolicyName,
    ProcessingOptions,
    StatusDescription,
    TaskDetails,
    TaskFilters,
    TaskId,
    TaskQueryScope,
    TaskReport,
    TaskSelection,
    TaskStatus,
)
from depmesh.policies.errors import ActionRequestTextFailed
from depmesh.policies.tests.make import make_processing_options
from depmesh.storage.errors import TaskDatabaseError
from depmesh.storage.tests.helpers import (
    database_path,
    deactivate_tasks,
    read_tasks,
    seed_completed_result,
    storage_scope,
)
from depmesh.tasks import (
    apply_decisions,
    complete_action_request,
    issue_action_request,
    load_processing_state,
    processing_frontier,
    query_tasks,
    resolve_task_selection,
)
from depmesh.tasks.errors import (
    ActionRequestStatusNotAllowed,
    ActionRequestUnavailable,
    StaleTask,
    StatusNotAllowed,
    TaskNotCurrent,
)
from depmesh.tasks.marking import _calculate_result_changes, _resolve_mark_targets, mark_tasks
from depmesh.tasks.tests.helpers import ALL_POLICIES, FULL_OUTPUT, queue, unrestricted_selection
from depmesh.workspace import workspace
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "runtime_settings", "storage_scope", "workspace_scope"]

REVIEW = ("review", "@/src/a.py", "@/README.md")
DOCUMENTATION = ("documentation", "@/src/a.py", "@/README.md")
COVERAGE = ("coverage", "@/src/a.py", "@/tests/a.py")
HIDDEN = ("hidden", "@/src/a.py", "@/README.md")


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestMarkTasks:
    @pytest.mark.parametrize(
        "selection",
        [
            TaskSelection(files=FilesetExpression("changes"), match=None),
            TaskSelection(files=frozenset({ProjectPathId("@/tests/a.py")}), match=EndpointMatch.target),
        ],
    )
    @pytest.mark.parametrize("obsolete", [False, True])
    def test_only_a_current_completed_id_can_be_excluded_by_file_selection_without_failing_the_batch(
        self, project: PathInput, obsolete: bool, selection: TaskSelection
    ) -> None:
        match, excluded = queue(COVERAGE, ("coverage", "@/src/b.py", "@/tests/b.py"))
        seed_completed_result(excluded.id, "failed", "keep")
        if obsolete:
            deactivate_tasks(excluded.id)
        before = read_tasks()
        (project / "changes.py").write_text('print("src/a.py")\nprint("tests/a.py")')
        filters = TaskFilters(task_ids=frozenset({TaskId(match.id), TaskId(excluded.id)}))

        result = mark_tasks(
            TaskStatus("passed"),
            report=None,
            allow_late=True,
            selection=selection,
            policy_names=(),
            filters=filters,
        )

        if obsolete:
            assert result.unwrap_err() == [TaskNotCurrent(task_id=TaskId(excluded.id))]
            assert read_tasks() == before
        else:
            assert result.unwrap() == 1
            by_id = {row.id: row for row in read_tasks()}
            assert by_id[match.id].status == "passed"
            assert by_id[excluded.id] == before[1]

    @pytest.mark.parametrize("completed", [False, True])
    def test_only_updates_visible_current_tasks_without_running_filesets_or_rediscovering_pairs(
        self, collected_output: CollectingEmitter, completed: bool, mocker: MockerFixture
    ) -> None:
        enumerate_files = mocker.patch("depmesh.filesets.selections.glob.enumerate_project_files")
        hidden, obsolete, current = queue(HIDDEN, DOCUMENTATION, REVIEW)
        if completed:
            seed_completed_result(obsolete.id, "passed", "earlier")
        deactivate_tasks(obsolete.id)
        before = {row.id: row for row in read_tasks()}

        assert (
            mark_tasks(
                TaskStatus("failed"),
                report=TaskReport("details"),
                allow_late=False,
                **ALL_POLICIES,
                filters=TaskFilters(),
            ).unwrap()
            == 1
        )

        enumerate_files.assert_not_called()
        stored = {row.id: row for row in read_tasks()}
        assert stored.keys() == before.keys()
        assert stored[hidden.id] == before[hidden.id]
        assert stored[obsolete.id] == before[obsolete.id]
        assert (stored[current.id].status, stored[current.id].report) == ("failed", "details")
        assert not collected_output.cells

    def test_allow_late_can_complete_current_and_obsolete_pending_tasks_together(self) -> None:
        old, current, other = queue(REVIEW, DOCUMENTATION, COVERAGE)
        deactivate_tasks(old.id)
        filters = TaskFilters(task_ids=frozenset({TaskId(old.id), TaskId(current.id)}))

        changed = mark_tasks(
            TaskStatus("failed"), report=TaskReport("details"), allow_late=True, **ALL_POLICIES, filters=filters
        ).unwrap()

        assert changed == 2
        assert {row.id: (row.current, row.status, row.report) for row in read_tasks()} == {
            old.id: (False, "failed", "details"),
            current.id: (True, "failed", "details"),
            other.id: (True, PENDING, None),
        }

    def test_resolves_the_glob_once_for_current_and_obsolete_pending_ids(self, mocker: MockerFixture) -> None:
        old, current, other_old, other_current = queue(
            REVIEW, DOCUMENTATION, COVERAGE, ("coverage", "@/src/b.py", "@/tests/b.py")
        )
        deactivate_tasks(old.id, other_old.id)
        before = {row.id: row for row in read_tasks()}
        discover = mocker.spy(GlobSelection, "discover_matches")

        changed = mark_tasks(
            TaskStatus("passed"),
            report=None,
            allow_late=True,
            selection=TaskSelection(files=FilesetExpression("@/*.md"), match=EndpointMatch.target),
            policy_names=(),
            filters=TaskFilters(task_ids=frozenset(TaskId(key) for key in before)),
        ).unwrap()

        discover.assert_called_once()
        assert changed == 2
        after = {row.id: row for row in read_tasks()}
        assert (after[old.id].current, after[old.id].status) == (False, "passed")
        assert (after[current.id].current, after[current.id].status) == (True, "passed")
        assert after[other_old.id] == before[other_old.id]
        assert after[other_current.id] == before[other_current.id]

    def test_default_skips_absent_hidden_and_obsolete_ids_when_replacing_a_result(self) -> None:
        current, hidden, pending, completed = queue(REVIEW, HIDDEN, COVERAGE, DOCUMENTATION)
        seed_completed_result(current.id, "failed", "original")
        seed_completed_result(completed.id, "failed", "retained")
        deactivate_tasks(pending.id, completed.id)
        before = {row.id: row for row in read_tasks()}
        filters = TaskFilters(task_ids=frozenset(TaskId(key) for key in (*before, 10**30)))

        changed = mark_tasks(
            TaskStatus("passed"), report=TaskReport("reviewed"), allow_late=False, **ALL_POLICIES, filters=filters
        ).unwrap()

        assert changed == 1
        after = {row.id: row for row in read_tasks()}
        assert after.keys() == before.keys()
        assert (after[current.id].status, after[current.id].report) == ("passed", "reviewed")
        for row in (hidden, pending, completed):
            assert after[row.id] == before[row.id]

    def test_allow_late_respects_other_filters_on_obsolete_pending_ids(self) -> None:
        (old,) = queue(REVIEW)
        task = TaskId(old.id)
        deactivate_tasks(task)
        before = read_tasks()
        filters = TaskFilters(task_ids=frozenset({task}))
        failed = TaskStatus("failed")

        assert (
            mark_tasks(
                failed,
                report=None,
                allow_late=True,
                **ALL_POLICIES,
                filters=filters.replace(statuses=frozenset({failed})),
            ).unwrap()
            == 0
        )
        assert (
            mark_tasks(
                failed,
                report=None,
                allow_late=True,
                selection=None,
                policy_names=[PolicyName("documentation")],
                filters=filters,
            ).unwrap()
            == 0
        )
        assert read_tasks() == before

    def test_requeue_skips_an_obsolete_pending_id(self) -> None:
        (old,) = queue(REVIEW)
        task = TaskId(old.id)
        deactivate_tasks(task)
        before = read_tasks()

        result = mark_tasks(
            PENDING, report=None, allow_late=False, **ALL_POLICIES, filters=TaskFilters(task_ids=frozenset({task}))
        )

        assert result.unwrap() == 0
        assert read_tasks() == before

    def test_combines_policy_match_mode_with_canonical_endpoints_and_current_status(self, project: PathInput) -> None:
        review, docs, coverage, other = queue(REVIEW, DOCUMENTATION, COVERAGE, ("review", "@/b", "@/README.md"))
        seed_completed_result(docs.id, "failed", "existing")
        (project / "changes.py").write_text("print('README.md')")
        filters = TaskFilters(sources=frozenset({ProjectPathId("@/src/a.py")}), statuses=frozenset({PENDING}))

        count = mark_tasks(
            TaskStatus("passed"),
            report=None,
            allow_late=False,
            selection=TaskSelection(files=FilesetExpression("changes"), match=None),
            policy_names=[PolicyName("documentation"), PolicyName("review")],
            filters=filters,
        ).unwrap()

        assert count == 1
        assert {row.id: row.status for row in read_tasks()} == {
            review.id: "passed",
            docs.id: "failed",
            coverage.id: PENDING,
            other.id: PENDING,
        }

    def test_direct_fileset_inherits_each_policy_match_mode(self, project: PathInput) -> None:
        review, docs, coverage = queue(REVIEW, DOCUMENTATION, COVERAGE)
        (project / "changes.py").write_text("print('src/a.py')")

        count = mark_tasks(
            TaskStatus("passed"),
            report=None,
            allow_late=False,
            selection=TaskSelection(files=FilesetExpression("changes"), match=None),
            policy_names=(),
            filters=TaskFilters(),
        ).unwrap()

        assert count == 2
        assert {row.id: row.status for row in read_tasks()} == {
            review.id: PENDING,
            docs.id: "passed",
            coverage.id: "passed",
        }

    @pytest.mark.parametrize("kind", ["hidden", "obsolete", "missing"])
    def test_allow_late_rejects_an_ineligible_id_without_updating_its_valid_peer(self, kind: str) -> None:
        valid, hidden, obsolete = queue(REVIEW, HIDDEN, DOCUMENTATION)
        seed_completed_result(obsolete.id, "passed", "retained")
        deactivate_tasks(obsolete.id)
        before = read_tasks()
        invalid = TaskId({"hidden": hidden.id, "obsolete": obsolete.id, "missing": 10**30}[kind])
        filters = TaskFilters(task_ids=frozenset({TaskId(valid.id), invalid}))

        result = mark_tasks(
            TaskStatus("failed"),
            report=None,
            allow_late=True,
            selection=None,
            policy_names=[PolicyName("review")],
            filters=filters,
        )

        assert result.unwrap_err() == [TaskNotCurrent(task_id=invalid)]
        assert read_tasks() == before

    def test_valid_id_excluded_by_a_filter_matches_nothing(self) -> None:
        before = queue(REVIEW, DOCUMENTATION)
        filters = TaskFilters(task_ids=frozenset({TaskId(before[0].id)}))

        result = mark_tasks(
            TaskStatus("passed"),
            report=None,
            allow_late=True,
            selection=None,
            policy_names=[PolicyName("documentation")],
            filters=filters,
        )

        assert result.unwrap() == 0
        assert read_tasks() == before

    def test_allow_late_enforces_id_eligibility_even_with_an_empty_fileset(self, project: PathInput) -> None:
        before = queue(COVERAGE)
        (project / "changes.py").touch()
        missing = TaskId(before[0].id + 1)
        filters = TaskFilters(task_ids=frozenset({missing}))

        result = mark_tasks(
            TaskStatus("passed"),
            report=None,
            allow_late=True,
            selection=TaskSelection(files=FilesetExpression("changes"), match=None),
            policy_names=(),
            filters=filters,
        )

        assert result.unwrap_err() == [TaskNotCurrent(task_id=missing)]
        assert read_tasks() == before

    @pytest.mark.parametrize("allow_late", [False, True])
    def test_disallowed_status_on_one_matching_policy_rejects_the_entire_batch(self, allow_late: bool) -> None:
        before = queue(REVIEW, COVERAGE)
        filters = TaskFilters(task_ids=frozenset(TaskId(row.id) for row in before))
        policy = PolicyName("coverage")
        active = workspace.get()
        restricted = PolicyDefinition.model_validate(
            {
                "relation": active.policies[policy].relation,
                "statuses": ["pending", "Passed"],
                "processors": {"accept": {"kind": "constant", "input": ["pending"], "output": ["Passed"]}},
            }
        )
        statuses = {**active.statuses, TaskStatus("Passed"): StatusDescription("OK.")}
        with workspace.scope(active.replace(policies={**active.policies, policy: restricted}, statuses=statuses)):
            result = mark_tasks(
                TaskStatus("passed"), report=None, allow_late=allow_late, **ALL_POLICIES, filters=filters
            )

        assert result.unwrap_err() == [StatusNotAllowed(policy=policy, status=TaskStatus("passed"))]
        assert read_tasks() == before

    def test_removed_status_is_still_filterable_but_cannot_be_assigned_again(self) -> None:
        (row,) = queue(REVIEW)
        seed_completed_result(row.id, " old ", "details")
        before = read_tasks()
        removed = TaskStatus(" old ")
        filters = TaskFilters(statuses=frozenset({removed}))

        result = mark_tasks(removed, report=None, allow_late=False, **ALL_POLICIES, filters=filters)

        assert result.unwrap_err() == [StatusNotAllowed(policy=PolicyName("review"), status=removed)]
        assert read_tasks() == before
        assert (
            mark_tasks(TaskStatus("passed"), report=None, allow_late=False, **ALL_POLICIES, filters=filters).unwrap()
            == 1
        )
        (updated,) = read_tasks()
        assert (updated.id, updated.status, updated.report) == (row.id, "passed", "details")

    def test_omitting_report_keeps_each_result_text_and_only_counts_changed_tasks(self) -> None:
        first, second, third = queue(REVIEW, DOCUMENTATION, COVERAGE)
        seed_completed_result(first.id, "passed", "one")
        seed_completed_result(second.id, "failed", "two")
        before = {row.id: row for row in read_tasks()}

        assert (
            mark_tasks(
                TaskStatus("failed"), report=None, allow_late=False, **ALL_POLICIES, filters=TaskFilters()
            ).unwrap()
            == 2
        )

        after = {row.id: row for row in read_tasks()}
        assert after[second.id] == before[second.id]
        assert {key: (row.status, row.report) for key, row in after.items()} == {
            first.id: ("failed", "one"),
            second.id: ("failed", "two"),
            third.id: ("failed", None),
        }

    @pytest.mark.parametrize("report", ["", "details\n"])
    def test_report_only_change_advances_age_once(self, report: str) -> None:
        (row,) = queue(REVIEW)
        seed_completed_result(row.id, "failed", None)
        (before,) = read_tasks()

        assert (
            mark_tasks(
                TaskStatus("failed"),
                report=TaskReport(report),
                allow_late=False,
                **ALL_POLICIES,
                filters=TaskFilters(),
            ).unwrap()
            == 1
        )

        (changed,) = read_tasks()
        assert changed.report == report
        assert changed.updated_at > before.updated_at
        assert (
            mark_tasks(
                TaskStatus("failed"),
                report=TaskReport(report),
                allow_late=False,
                **ALL_POLICIES,
                filters=TaskFilters(),
            ).unwrap()
            == 0
        )
        assert read_tasks() == [changed]

    def test_requeues_completed_results_once_in_id_order_after_existing_pending_tasks(self) -> None:
        first, second, survivor = queue(REVIEW, DOCUMENTATION, COVERAGE)
        seed_completed_result(second.id, "passed", None)
        seed_completed_result(first.id, "failed", "details")

        assert mark_tasks(PENDING, report=None, allow_late=False, **ALL_POLICIES, filters=TaskFilters()).unwrap() == 2

        after = read_tasks()
        assert survivor in after
        queued = storage.task_details(
            workspace.get().policies, filters=TaskFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()
        assert [row.task_id for row in queued] == [survivor.id, first.id, second.id]
        assert sorted((row.id, row.status, row.report) for row in after if row.id != survivor.id) == [
            (first.id, PENDING, None),
            (second.id, PENDING, None),
        ]
        assert mark_tasks(PENDING, report=None, allow_late=False, **ALL_POLICIES, filters=TaskFilters()).unwrap() == 0
        assert read_tasks() == after

    def test_rejects_an_unknown_fileset_before_opening_storage(self) -> None:
        missing = FilesetName("missing")
        result = mark_tasks(
            PENDING,
            report=None,
            allow_late=False,
            selection=TaskSelection(files=FilesetExpression(missing), match=None),
            policy_names=[PolicyName("review")],
            filters=TaskFilters(),
        )

        assert result.unwrap_err() == [UnknownFilesetArgument(scope=("--fileset",), fileset=missing)]
        assert not runtime_config.get().cache.root.exists()

    def test_propagates_fileset_failure_before_opening_storage(self, project: PathInput) -> None:
        (project / "changes.py").write_text("raise SystemExit(7)")
        result = mark_tasks(
            PENDING,
            report=None,
            allow_late=False,
            selection=TaskSelection(files=FilesetExpression("changes"), match=None),
            policy_names=(),
            filters=TaskFilters(),
        )

        assert result.unwrap_err() == [
            FilesetCommandFailed(scope=("fileset expression", "fileset `changes`"), returncode=7, stderr="")
        ]
        assert not runtime_config.get().cache.root.exists()

    def test_report_read_failure_leaves_the_entire_batch_unchanged(self, mocker: MockerFixture) -> None:
        completed, _ = queue(REVIEW, DOCUMENTATION)
        seed_completed_result(completed.id, "failed", "preserve")
        before = read_tasks()
        error = TaskDatabaseError(path=database_path(), reason="read failed")
        mocker.patch.object(storage, "task_reports", return_value=Err([error]))

        assert mark_tasks(
            TaskStatus("passed"), report=None, allow_late=False, **ALL_POLICIES, filters=TaskFilters()
        ).unwrap_err() == [error]
        assert read_tasks() == before

    def test_propagates_write_failure_without_returning_a_count(self, mocker: MockerFixture) -> None:
        before = queue(REVIEW)
        error = TaskDatabaseError(path=database_path(), reason="write failed")
        mocker.patch.object(storage, "update_results", return_value=Err([error]))

        result = mark_tasks(TaskStatus("failed"), report=None, allow_late=False, **ALL_POLICIES, filters=TaskFilters())

        assert result.unwrap_err() == [error]
        assert read_tasks() == before


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestCompleteActionRequest:
    @pytest.fixture
    def options(self, workspace_scope: None) -> ProcessingOptions:
        return make_processing_options(
            project_config.get().config_path, policy_names=(PolicyName("documentation"), PolicyName("review"))
        )

    @staticmethod
    def issue_review(task_id: int, report: str, options: ProcessingOptions) -> ActionRequestId:
        seed_completed_result(task_id, "failed", report)
        request = ActionRequest(
            policy=PolicyName("review"),
            task_id=TaskId(task_id),
            text=f"Assess {report}",
            transitions=(TaskStatus("passed"), PENDING, TaskStatus("failed")),
        )
        return issue_action_request(request, options).unwrap()

    @pytest.fixture(autouse=True)
    def action_requests(self, workspace_scope: None) -> Iterator[None]:
        active = workspace.get()
        policy = PolicyName("review")
        definition = PolicyDefinition.model_validate(
            {
                "relation": active.policies[policy].relation,
                "files": "changes",
                "statuses": ["pending", "suspected", "failed", "passed"],
                "processors": {
                    "assess": {"kind": "constant", "input": ["pending"], "output": ["failed"]},
                    "resolve": {
                        "kind": "action_request",
                        "input": ["failed"],
                        "output": ["passed", "pending", "failed"],
                        "text": "Assess {report}",
                    },
                },
            }
        )
        statuses = {**active.statuses, TaskStatus("suspected"): StatusDescription("Awaiting review.")}
        with workspace.scope(active.replace(policies={**active.policies, policy: definition}, statuses=statuses)):
            yield

    @pytest.mark.parametrize(
        ("report", "expected"), [(None, "Evidence."), (TaskReport(""), ""), (TaskReport(" New.\n"), " New.\n")]
    )
    def test_updates_only_the_identified_task_for_a_shared_pair(
        self, options: ProcessingOptions, report: TaskReport | None, expected: str
    ) -> None:
        other, target = queue(DOCUMENTATION, REVIEW)
        request_id = self.issue_review(target.id, "Evidence.", options)

        completed = complete_action_request(
            request_id, TaskStatus("passed"), report=report, config_path=options.config_path
        ).unwrap()

        assert completed.tasks_changed == 1
        assert completed.options == options
        assert storage.find_action_request(request_id).unwrap() is None
        stored = read_tasks()
        assert other in stored
        assert {row.id: (row.status, row.report) for row in stored} == {
            other.id: ("pending", None),
            target.id: ("passed", expected),
        }

    def test_requeues_after_existing_work_and_clears_the_report(self, options: ProcessingOptions) -> None:
        task, pending = queue(REVIEW, DOCUMENTATION)
        request_id = self.issue_review(task.id, "Withdraw.", options)

        completed = complete_action_request(request_id, PENDING, report=None, config_path=options.config_path).unwrap()

        assert completed.tasks_changed == 1
        queued = query_tasks(
            **ALL_POLICIES, filters=TaskFilters(), scope=TaskQueryScope.current, **FULL_OUTPUT
        ).unwrap()
        assert [(row.task_id, row.status, row.report) for row in queued] == [
            (pending.id, PENDING, None),
            (task.id, PENDING, None),
        ]

    def test_accepts_an_outstanding_pending_request_outside_the_frontier(self, options: ProcessingOptions) -> None:
        predecessor, task = queue(("documentation", "@/rules", "@/src/a.py"), DOCUMENTATION)
        request = ActionRequest(
            policy=PolicyName("documentation"),
            task_id=TaskId(task.id),
            text="Check @/src/a.py against @/README.md.",
            transitions=(TaskStatus("passed"), TaskStatus("failed")),
        )
        request_id = issue_action_request(request, options).unwrap()

        completed = complete_action_request(
            request_id, TaskStatus("failed"), report=TaskReport("Findings."), config_path=options.config_path
        ).unwrap()

        assert completed.tasks_changed == 1
        stored = {row.id: row for row in read_tasks()}
        assert stored[predecessor.id] == predecessor
        updated = stored[task.id]
        assert (updated.status, updated.report, updated.queued_at) == ("failed", "Findings.", None)

    def test_tasks_mark_can_override_a_processor_and_invalidates_the_request(self, options: ProcessingOptions) -> None:
        (task,) = queue(REVIEW)
        request_id = self.issue_review(task.id, "Retained.", options)
        filters = TaskFilters(task_ids=frozenset({TaskId(task.id)}))

        assert (
            mark_tasks(
                TaskStatus("suspected"), report=None, allow_late=False, **ALL_POLICIES, filters=filters
            ).unwrap()
            == 1
        )
        before = read_tasks()
        assert [(row.id, row.status, row.report) for row in before] == [(task.id, "suspected", "Retained.")]

        result = complete_action_request(
            request_id, TaskStatus("passed"), report=None, config_path=options.config_path
        )

        assert result.unwrap_err() == [ActionRequestUnavailable(action_request_id=request_id)]
        assert read_tasks() == before

    def test_self_transition_consumes_the_request_without_changing_the_task_age(
        self, options: ProcessingOptions
    ) -> None:
        (task,) = queue(REVIEW)
        request_id = self.issue_review(task.id, "Retained.", options)
        before = read_tasks()

        completed = complete_action_request(
            request_id, TaskStatus("failed"), report=None, config_path=options.config_path
        ).unwrap()

        assert completed.tasks_changed == 0
        assert storage.find_action_request(request_id).unwrap() is None
        retry = complete_action_request(request_id, TaskStatus("passed"), report=None, config_path=options.config_path)
        assert retry.unwrap_err() == [ActionRequestUnavailable(action_request_id=request_id)]
        assert read_tasks() == before

    @pytest.mark.parametrize("status", ["suspected", "Passed", "unknown", " passed "])
    def test_rejects_status_outside_the_allowed_outputs_even_if_the_policy_declares_it(
        self, options: ProcessingOptions, status: str
    ) -> None:
        (task,) = queue(REVIEW)
        request_id = self.issue_review(task.id, "Retain.", options)
        before = read_tasks()

        result = complete_action_request(
            request_id, TaskStatus(status), report=TaskReport("Replace."), config_path=options.config_path
        )

        assert result.unwrap_err() == [
            ActionRequestStatusNotAllowed(action_request_id=request_id, status=TaskStatus(status))
        ]
        assert storage.find_action_request(request_id).unwrap() is not None
        assert read_tasks() == before

    @pytest.mark.parametrize(
        "case", ["hidden", "automatic", "removed", "terminal", "instructions", "order", "configuration"]
    )
    def test_rejects_an_incompatible_configuration_without_changing_the_request(
        self, case: str, options: ProcessingOptions, project: PathInput
    ) -> None:
        (task,) = queue(REVIEW)
        request_id = self.issue_review(task.id, "Retained.", options)
        before = read_tasks()
        saved = storage.find_action_request(request_id).unwrap()
        active = workspace.get()
        policies = dict(active.policies)
        name = PolicyName("review")
        config_path = options.config_path
        if case == "configuration":
            config_path = ProjectConfigPath(project / "other.toml")
        elif case == "hidden":
            del policies[name]
        else:
            data = policies[name].model_dump(mode="json")
            processor = data["processors"]["resolve"]
            if case == "automatic":
                data["processors"]["resolve"] = {"kind": "constant", "input": ["failed"], "output": ["passed"]}
            elif case == "terminal":
                del data["processors"]["resolve"]
            elif case == "removed":
                del data["processors"]["resolve"]
                data["processors"]["assess"]["output"] = ["passed"]
                data["statuses"].remove("failed")
            elif case == "instructions":
                processor["text"] = "Review {report}"
            elif case == "order":
                processor["output"].reverse()
            policies[name] = PolicyDefinition.model_validate(data)

        with workspace.scope(active.replace(policies=policies)):
            result = complete_action_request(request_id, TaskStatus("passed"), report=None, config_path=config_path)

        assert result.unwrap_err() == [ActionRequestUnavailable(action_request_id=request_id)]
        assert storage.find_action_request(request_id).unwrap() == saved
        assert read_tasks() == before

    def test_formatting_failure_preserves_the_request_and_task(self, options: ProcessingOptions) -> None:
        (task,) = queue(REVIEW)
        request_id = self.issue_review(task.id, "Retained.", options)
        before = read_tasks()
        saved = storage.find_action_request(request_id).unwrap()
        active = workspace.get()
        name = PolicyName("review")
        data = active.policies[name].model_dump(mode="json")
        data["processors"]["resolve"]["text"] = "{report[99]}"
        policies = {**active.policies, name: PolicyDefinition.model_validate(data)}

        with workspace.scope(active.replace(policies=policies)):
            result = complete_action_request(
                request_id, TaskStatus("passed"), report=None, config_path=options.config_path
            )

        assert result.is_err(ActionRequestTextFailed)
        assert storage.find_action_request(request_id).unwrap() == saved
        assert read_tasks() == before

    def test_an_eligible_task_alone_does_not_authorize_completion(self, options: ProcessingOptions) -> None:
        (task,) = queue(REVIEW)
        seed_completed_result(task.id, "failed", "Retained.")
        guessed = ActionRequestId.build(task.id)
        before = read_tasks()

        result = complete_action_request(guessed, TaskStatus("passed"), report=None, config_path=options.config_path)

        assert result.unwrap_err() == [ActionRequestUnavailable(action_request_id=guessed)]
        assert read_tasks() == before

    @pytest.mark.parametrize("operation", ["find_action_request", "task_details", "task_reports", "update_results"])
    def test_propagates_storage_failure_without_changing_the_request(
        self, options: ProcessingOptions, operation: str, mocker: MockerFixture
    ) -> None:
        (task,) = queue(REVIEW)
        request_id = self.issue_review(task.id, "Retained.", options)
        before = read_tasks()
        saved = storage.find_action_request(request_id).unwrap()
        failure = TaskDatabaseError(path=database_path(), reason="storage unavailable")
        patched = mocker.patch.object(storage, operation, return_value=Err([failure]))

        result = complete_action_request(
            request_id, TaskStatus("passed"), report=None, config_path=options.config_path
        )

        assert result.unwrap_err() == [failure]
        mocker.stop(patched)
        assert storage.find_action_request(request_id).unwrap() == saved
        assert read_tasks() == before


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestResolveMarkTargets:
    def test_selects_current_and_retained_ids_with_the_same_file_filter_without_writing(self) -> None:
        old, current, excluded = queue(REVIEW, DOCUMENTATION, COVERAGE)
        seed_completed_result(current.id, "failed", "details")
        deactivate_tasks(old.id, excluded.id)
        before = read_tasks()
        selection = TaskSelection(files=frozenset({ProjectPathId("@/README.md")}), match=EndpointMatch.target)
        resolved = resolve_task_selection(selection=selection, policy_names=()).unwrap()
        filters = TaskFilters(task_ids=frozenset(TaskId(row.id) for row in before))

        targets = _resolve_mark_targets(
            TaskStatus("passed"), allow_late=True, selection=resolved, filters=filters
        ).unwrap()

        assert len(targets) == 2
        assert {row.task_id: (row.status, row.report) for row in targets} == {
            current.id: ("failed", "details"),
            old.id: (PENDING, None),
        }
        assert read_tasks() == before

    def test_reports_ineligible_ids_and_disallowed_statuses_together(self) -> None:
        old, hidden = queue(REVIEW, HIDDEN)
        deactivate_tasks(old.id)
        before = read_tasks()
        filters = TaskFilters(task_ids=frozenset({TaskId(old.id), TaskId(hidden.id)}))
        invalid = TaskStatus("unknown")

        result = _resolve_mark_targets(invalid, allow_late=True, selection=unrestricted_selection(), filters=filters)

        assert result.unwrap_err() == [
            TaskNotCurrent(task_id=TaskId(hidden.id)),
            StatusNotAllowed(policy=PolicyName("review"), status=invalid),
        ]
        assert read_tasks() == before


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestApplyDecisions:
    @pytest.fixture(autouse=True)
    def automatic_review(self, workspace_scope: None) -> Iterator[None]:
        active = workspace.get()
        name = PolicyName("review")
        policy = PolicyDefinition.model_validate(
            {
                "relation": active.policies[name].relation,
                "statuses": ["failed", "pending", "passed"],
                "processors": {
                    "assess": {
                        "kind": "command",
                        "command": ["./assess"],
                        "input": ["pending"],
                        "output": ["failed", "passed"],
                        "batch_by": "frontier",
                    },
                    "retry": {"kind": "constant", "input": ["failed"], "output": ["pending"]},
                },
            }
        )
        with workspace.scope(active.replace(policies={**active.policies, name: policy})):
            yield

    def test_saves_unaffected_results_and_reports_each_stale_id_once_in_batch_order(self, project: PathInput) -> None:
        first, valid, last, outside = queue(
            ("review", "@/a", "@/b"),
            ("review", "@/x", "@/y"),
            ("review", "@/a", "@/c"),
            ("review", "@/a", "@/d"),
        )
        state = load_processing_state(selection=unrestricted_selection()).unwrap()
        batch = [row for row, _ in reversed(processing_frontier(state).unwrap().ready[:3])]
        (project / "a").touch()
        (project / "b").touch()
        decisions = {row.task_id: (TaskStatus("failed"), TaskReport("details")) for row in batch}

        result = apply_decisions(batch, decisions, state=state, verify_files=True)

        assert result.unwrap_err() == [
            StaleTask(task_id=TaskId(last.id)),
            StaleTask(task_id=TaskId(first.id)),
        ]
        assert [(row.task_id, row.status, row.report) for row, _ in processing_frontier(state).unwrap().ready] == [
            (valid.id, "failed", "details"),
            (first.id, PENDING, None),
            (last.id, PENDING, None),
            (outside.id, PENDING, None),
        ]
        after = {row.id: row for row in read_tasks()}
        assert after[first.id] == first
        assert after[last.id] == last
        assert after[outside.id] == outside
        assert (after[valid.id].status, after[valid.id].report, after[valid.id].queued_at) == (
            "failed",
            "details",
            None,
        )

    def test_ineligible_endpoint_invalidates_the_decision_even_for_an_initially_missing_file(
        self, project: PathInput
    ) -> None:
        before = queue(("review", "@/x", "@/y"))
        state = load_processing_state(selection=unrestricted_selection()).unwrap()
        batch = [row for row, _ in processing_frontier(state).unwrap().ready]
        task_id = batch[0].task_id
        (project / "y").mkdir()

        result = apply_decisions(batch, {task_id: (TaskStatus("passed"), None)}, state=state, verify_files=True)

        assert result.unwrap_err() == [StaleTask(task_id=task_id)]
        assert read_tasks() == before

    @pytest.mark.parametrize("operation", ["differing_current_tasks", "update_results"])
    def test_storage_failure_leaves_the_batch_unchanged(self, operation: str, mocker: MockerFixture) -> None:
        before = queue(("review", "@/x", "@/y"))
        state = load_processing_state(selection=unrestricted_selection()).unwrap()
        frontier = processing_frontier(state).unwrap()
        batch = [row for row, _ in frontier.ready]
        error = TaskDatabaseError(path=database_path(), reason="storage unavailable")
        mocker.patch.object(storage, operation, return_value=Err([error]))

        result = apply_decisions(
            batch, {batch[0].task_id: (TaskStatus("passed"), None)}, state=state, verify_files=True
        )

        assert result.unwrap_err() == [error]
        assert processing_frontier(state).unwrap() == frontier
        assert read_tasks() == before

    def test_without_file_verification_requeues_even_after_a_file_appears(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        (row,) = queue(("review", "@/x", "@/y"))
        seed_completed_result(row.id, "failed", "withdraw")
        _, waiting = queue(("review", "@/a", "@/b"))
        state = load_processing_state(selection=unrestricted_selection()).unwrap()
        (retry, _), _ = processing_frontier(state).unwrap().ready
        assert (retry.task_id, retry.report) == (row.id, "withdraw")
        times = mocker.spy(storage, "task_order_times")
        (project / "y").touch()

        apply_decisions([retry], {retry.task_id: (PENDING, None)}, state=state, verify_files=False).unwrap()

        ready = processing_frontier(state).unwrap().ready
        assert [(task.task_id, task.status, task.report, processor.kind) for task, processor in ready] == [
            (waiting.id, PENDING, None, "command"),
            (row.id, PENDING, None, "command"),
        ]
        times.assert_called_once()
        assert set(times.call_args.args[0]) == {row.id}
        unchanged, stored = read_tasks()
        assert unchanged == waiting
        assert (stored.status, stored.report) == ("pending", None)
        assert stored.queued_at is not None


class TestCalculateResultChanges:
    @pytest.mark.parametrize(
        ("status", "report", "expected"),
        [
            (TaskStatus("failed"), None, {2: None}),
            (TaskStatus("passed"), None, {1: "details", 2: None}),
            (TaskStatus("failed"), TaskReport(""), {1: "", 2: ""}),
            (PENDING, None, {1: None}),
        ],
    )
    def test_returns_only_changes_with_their_final_reports(
        self, status: TaskStatus, report: TaskReport | None, expected: dict[int, str | None]
    ) -> None:
        failed = TaskDetails(
            task_id=TaskId(1),
            policy=PolicyName("review"),
            source=ProjectPathId("@/src/a.py"),
            target=ProjectPathId("@/README.md"),
            source_state=FileState.present,
            target_state=FileState.present,
            status=TaskStatus("failed"),
            report=TaskReport("details"),
        )
        pending = failed.replace(task_id=TaskId(2), source=ProjectPathId("@/src/b.py"), status=PENDING, report=None)

        updates = ((task, (status, report)) for task in (failed, pending))
        assert _calculate_result_changes(updates) == {key: (status, text) for key, text in expected.items()}

    def test_no_targets(self) -> None:
        assert _calculate_result_changes([]) == {}
