from collections.abc import Iterator

import pytest
from llm_tool_cli.config.project import project_config
from llm_tool_cli.config.runtime import runtime_config
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.core.result import Err
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectConfigPath, ProjectPathId
from pytest_mock import MockerFixture

from depmesh import storage
from depmesh.check_records import apply_decisions, complete_action_request, issue_action_request, query_records
from depmesh.check_records.errors import (
    ActionRequestStatusNotAllowed,
    ActionRequestUnavailable,
    RecordNotCurrent,
    StaleRecord,
    StatusNotAllowed,
)
from depmesh.check_records.marking import _calculate_result_changes, _resolve_mark_targets, mark_records
from depmesh.check_records.tests.helpers import ALL_CHECKS, FULL_OUTPUT, queue
from depmesh.checks.entities import (
    PENDING,
    ActionRequest,
    ActionRequestId,
    CheckContext,
    CheckDefinition,
    CheckName,
    CheckReport,
    CheckStatus,
    PairSelectionPolicy,
    ProcessingOptions,
    RecordDetails,
    RecordFilters,
    RecordId,
    RecordQueryScope,
    RecordSelection,
)
from depmesh.checks.tests.make import make_processing_options
from depmesh.domain.entities import FilesetName, FileState, RelationId
from depmesh.filesets.errors import FilesetCommandFailed, UnknownFilesetArgument
from depmesh.storage.errors import CheckDatabaseError
from depmesh.storage.tests.helpers import (
    database_path,
    deactivate_records,
    read_records,
    seed_completed_result,
    storage_scope,
)
from depmesh.workspace import workspace
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "runtime_settings", "storage_scope", "workspace_scope"]

REVIEW = ("review", "@/src/a.py", "@/README.md")
DOCUMENTATION = ("documentation", "@/src/a.py", "@/README.md")
COVERAGE = ("coverage", "@/src/a.py", "@/tests/a.py")
HIDDEN = ("hidden", "@/src/a.py", "@/README.md")


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestMarkRecords:
    @pytest.mark.parametrize(
        "selection",
        [
            RecordSelection(files=FilesetName("changes"), policy=None),
            RecordSelection(files=frozenset({ProjectPathId("@/tests/a.py")}), policy=PairSelectionPolicy.target),
        ],
    )
    @pytest.mark.parametrize("obsolete", [False, True])
    def test_only_a_current_completed_id_can_be_excluded_by_file_selection_without_failing_the_batch(
        self, project: PathInput, obsolete: bool, selection: RecordSelection
    ) -> None:
        match, excluded = queue(COVERAGE, ("coverage", "@/src/b.py", "@/tests/b.py"))
        seed_completed_result(excluded.id, "failed", "keep")
        if obsolete:
            deactivate_records(excluded.id)
        before = read_records()
        (project / "changes.py").write_text('print("src/a.py")\nprint("tests/a.py")')
        filters = RecordFilters(record_ids=frozenset({RecordId(match.id), RecordId(excluded.id)}))

        result = mark_records(
            CheckStatus("passed"),
            report=None,
            if_current=False,
            selection=selection,
            check_names=(),
            relation_filters=(),
            filters=filters,
        )

        if obsolete:
            assert result.unwrap_err() == [RecordNotCurrent(record_id=RecordId(excluded.id))]
            assert read_records() == before
        else:
            assert result.unwrap() == 1
            by_id = {row.id: row for row in read_records()}
            assert by_id[match.id].status == "passed"
            assert by_id[excluded.id] == before[1]

    @pytest.mark.parametrize("completed", [False, True])
    def test_only_updates_visible_current_records_without_running_filesets_or_rediscovering_pairs(
        self, project: PathInput, collected_output: CollectingEmitter, completed: bool
    ) -> None:
        (project / "src").symlink_to(project / "tests")
        hidden, obsolete, current = queue(HIDDEN, DOCUMENTATION, REVIEW)
        if completed:
            seed_completed_result(obsolete.id, "passed", "earlier")
        deactivate_records(obsolete.id)
        before = {row.id: row for row in read_records()}

        assert (
            mark_records(
                CheckStatus("failed"),
                report=CheckReport("details"),
                if_current=False,
                **ALL_CHECKS,
                filters=RecordFilters(),
            ).unwrap()
            == 1
        )

        stored = {row.id: row for row in read_records()}
        assert stored.keys() == before.keys()
        assert stored[hidden.id] == before[hidden.id]
        assert stored[obsolete.id] == before[obsolete.id]
        assert (stored[current.id].status, stored[current.id].report) == ("failed", "details")
        assert not collected_output.cells

    def test_explicit_ids_can_complete_current_and_obsolete_pending_records_together(self) -> None:
        old, current, other = queue(REVIEW, DOCUMENTATION, COVERAGE)
        deactivate_records(old.id)
        filters = RecordFilters(record_ids=frozenset({RecordId(old.id), RecordId(current.id)}))

        changed = mark_records(
            CheckStatus("failed"), report=CheckReport("details"), if_current=False, **ALL_CHECKS, filters=filters
        ).unwrap()

        assert changed == 2
        assert {row.id: (row.current, row.status, row.report) for row in read_records()} == {
            old.id: (False, "failed", "details"),
            current.id: (True, "failed", "details"),
            other.id: (True, PENDING, None),
        }

    def test_if_current_skips_absent_hidden_and_obsolete_ids_when_replacing_a_result(self) -> None:
        current, hidden, pending, completed = queue(REVIEW, HIDDEN, COVERAGE, DOCUMENTATION)
        seed_completed_result(current.id, "failed", "original")
        seed_completed_result(completed.id, "failed", "retained")
        deactivate_records(pending.id, completed.id)
        before = {row.id: row for row in read_records()}
        filters = RecordFilters(record_ids=frozenset(RecordId(key) for key in (*before, 10**30)))

        changed = mark_records(
            CheckStatus("passed"), report=CheckReport("reviewed"), if_current=True, **ALL_CHECKS, filters=filters
        ).unwrap()

        assert changed == 1
        after = {row.id: row for row in read_records()}
        assert after.keys() == before.keys()
        assert (after[current.id].status, after[current.id].report) == ("passed", "reviewed")
        for row in (hidden, pending, completed):
            assert after[row.id] == before[row.id]

    def test_unmatched_filters_skip_an_obsolete_pending_id(self) -> None:
        (old,) = queue(REVIEW)
        record = RecordId(old.id)
        deactivate_records(record)
        before = read_records()
        filters = RecordFilters(record_ids=frozenset({record}))
        failed = CheckStatus("failed")

        assert (
            mark_records(
                failed,
                report=None,
                if_current=False,
                **ALL_CHECKS,
                filters=filters.replace(statuses=frozenset({failed})),
            ).unwrap()
            == 0
        )
        assert (
            mark_records(
                failed,
                report=None,
                if_current=False,
                selection=None,
                check_names=[CheckName("documentation")],
                relation_filters=(),
                filters=filters,
            ).unwrap()
            == 0
        )
        assert read_records() == before

    def test_cannot_requeue_an_obsolete_pending_id(self) -> None:
        (old,) = queue(REVIEW)
        record = RecordId(old.id)
        deactivate_records(record)
        before = read_records()

        result = mark_records(
            PENDING, report=None, if_current=False, **ALL_CHECKS, filters=RecordFilters(record_ids=frozenset({record}))
        )

        assert result.unwrap_err() == [RecordNotCurrent(record_id=record)]
        assert read_records() == before

    def test_combines_check_policy_with_canonical_endpoints_and_current_status(self, project: PathInput) -> None:
        review, docs, coverage, other = queue(REVIEW, DOCUMENTATION, COVERAGE, ("review", "@/b", "@/README.md"))
        seed_completed_result(docs.id, "failed", "existing")
        (project / "changes.py").write_text("print('README.md')")
        filters = RecordFilters(sources=frozenset({ProjectPathId("@/src/a.py")}), statuses=frozenset({PENDING}))

        count = mark_records(
            CheckStatus("passed"),
            report=None,
            if_current=False,
            selection=RecordSelection(files=FilesetName("changes"), policy=None),
            check_names=(),
            relation_filters=[RelationId("docs")],
            filters=filters,
        ).unwrap()

        assert count == 1
        assert {row.id: row.status for row in read_records()} == {
            review.id: "passed",
            docs.id: "failed",
            coverage.id: PENDING,
            other.id: PENDING,
        }

    def test_direct_fileset_inherits_each_checks_own_pair_policy(self, project: PathInput) -> None:
        review, docs, coverage = queue(REVIEW, DOCUMENTATION, COVERAGE)
        (project / "changes.py").write_text("print('src/a.py')")

        count = mark_records(
            CheckStatus("passed"),
            report=None,
            if_current=False,
            selection=RecordSelection(files=FilesetName("changes"), policy=None),
            check_names=(),
            relation_filters=(),
            filters=RecordFilters(),
        ).unwrap()

        assert count == 2
        assert {row.id: row.status for row in read_records()} == {
            review.id: PENDING,
            docs.id: "passed",
            coverage.id: "passed",
        }

    @pytest.mark.parametrize("kind", ["hidden", "obsolete", "missing"])
    def test_rejects_an_ineligible_id_without_updating_its_valid_peer(self, kind: str) -> None:
        valid, hidden, obsolete = queue(REVIEW, HIDDEN, DOCUMENTATION)
        seed_completed_result(obsolete.id, "passed", "retained")
        deactivate_records(obsolete.id)
        before = read_records()
        invalid = RecordId({"hidden": hidden.id, "obsolete": obsolete.id, "missing": 10**30}[kind])
        filters = RecordFilters(record_ids=frozenset({RecordId(valid.id), invalid}))

        result = mark_records(
            CheckStatus("failed"),
            report=None,
            if_current=False,
            selection=None,
            check_names=[CheckName("review")],
            relation_filters=(),
            filters=filters,
        )

        assert result.unwrap_err() == [RecordNotCurrent(record_id=invalid)]
        assert read_records() == before

    def test_valid_id_excluded_by_a_filter_matches_nothing(self) -> None:
        before = queue(REVIEW, DOCUMENTATION)
        filters = RecordFilters(record_ids=frozenset({RecordId(before[0].id)}))

        result = mark_records(
            CheckStatus("passed"),
            report=None,
            if_current=False,
            selection=None,
            check_names=[CheckName("documentation")],
            relation_filters=(),
            filters=filters,
        )

        assert result.unwrap() == 0
        assert read_records() == before

    def test_enforces_id_eligibility_even_with_an_empty_fileset(self, project: PathInput) -> None:
        before = queue(COVERAGE)
        (project / "changes.py").touch()
        missing = RecordId(before[0].id + 1)
        filters = RecordFilters(record_ids=frozenset({missing}))

        result = mark_records(
            CheckStatus("passed"),
            report=None,
            if_current=False,
            selection=RecordSelection(files=FilesetName("changes"), policy=None),
            check_names=(),
            relation_filters=(),
            filters=filters,
        )

        assert result.unwrap_err() == [RecordNotCurrent(record_id=missing)]
        assert read_records() == before

    @pytest.mark.parametrize("if_current", [False, True])
    def test_disallowed_status_on_one_matching_check_rejects_the_entire_batch(self, if_current: bool) -> None:
        before = queue(REVIEW, COVERAGE)
        filters = RecordFilters(record_ids=frozenset(RecordId(row.id) for row in before))
        check = CheckName("coverage")
        active = workspace.get()
        restricted = CheckDefinition.model_validate(
            {
                "relation": active.checks[check].relation,
                "statuses": {"pending": "No result.", "Passed": "OK."},
                "processors": {"accept": {"kind": "constant", "input": ["pending"], "output": ["Passed"]}},
            }
        )
        with workspace.scope(active.replace(checks={**active.checks, check: restricted})):
            result = mark_records(
                CheckStatus("passed"), report=None, if_current=if_current, **ALL_CHECKS, filters=filters
            )

        assert result.unwrap_err() == [StatusNotAllowed(check=check, status=CheckStatus("passed"))]
        assert read_records() == before

    def test_removed_status_is_still_filterable_but_cannot_be_assigned_again(self) -> None:
        (row,) = queue(REVIEW)
        seed_completed_result(row.id, " old ", "details")
        before = read_records()
        removed = CheckStatus(" old ")
        filters = RecordFilters(statuses=frozenset({removed}))

        result = mark_records(removed, report=None, if_current=False, **ALL_CHECKS, filters=filters)

        assert result.unwrap_err() == [StatusNotAllowed(check=CheckName("review"), status=removed)]
        assert read_records() == before
        assert (
            mark_records(CheckStatus("passed"), report=None, if_current=False, **ALL_CHECKS, filters=filters).unwrap()
            == 1
        )
        (updated,) = read_records()
        assert (updated.id, updated.status, updated.report) == (row.id, "passed", "details")

    def test_omitting_report_keeps_each_result_text_and_only_counts_changed_records(self) -> None:
        first, second, third = queue(REVIEW, DOCUMENTATION, COVERAGE)
        seed_completed_result(first.id, "passed", "one")
        seed_completed_result(second.id, "failed", "two")
        before = {row.id: row for row in read_records()}

        assert (
            mark_records(
                CheckStatus("failed"), report=None, if_current=False, **ALL_CHECKS, filters=RecordFilters()
            ).unwrap()
            == 2
        )

        after = {row.id: row for row in read_records()}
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
        (before,) = read_records()

        assert (
            mark_records(
                CheckStatus("failed"),
                report=CheckReport(report),
                if_current=False,
                **ALL_CHECKS,
                filters=RecordFilters(),
            ).unwrap()
            == 1
        )

        (changed,) = read_records()
        assert changed.report == report
        assert changed.updated_at > before.updated_at
        assert (
            mark_records(
                CheckStatus("failed"),
                report=CheckReport(report),
                if_current=False,
                **ALL_CHECKS,
                filters=RecordFilters(),
            ).unwrap()
            == 0
        )
        assert read_records() == [changed]

    def test_requeues_completed_results_once_in_id_order_after_existing_pending_records(self) -> None:
        first, second, survivor = queue(REVIEW, DOCUMENTATION, COVERAGE)
        seed_completed_result(second.id, "passed", None)
        seed_completed_result(first.id, "failed", "details")

        assert (
            mark_records(PENDING, report=None, if_current=False, **ALL_CHECKS, filters=RecordFilters()).unwrap() == 2
        )

        after = read_records()
        assert survivor in after
        queued = storage.record_details(
            workspace.get().checks, filters=RecordFilters(), selections=None, obsolete=False, limit=None
        ).unwrap()
        assert [row.record_id for row in queued] == [survivor.id, first.id, second.id]
        assert sorted((row.id, row.status, row.report) for row in after if row.id != survivor.id) == [
            (first.id, PENDING, None),
            (second.id, PENDING, None),
        ]
        assert (
            mark_records(PENDING, report=None, if_current=False, **ALL_CHECKS, filters=RecordFilters()).unwrap() == 0
        )
        assert read_records() == after

    def test_rejects_an_unknown_fileset_even_when_the_relation_filter_excludes_every_check(self) -> None:
        missing = FilesetName("missing")
        result = mark_records(
            PENDING,
            report=None,
            if_current=False,
            selection=RecordSelection(files=missing, policy=None),
            check_names=[CheckName("review")],
            relation_filters=[RelationId("tests")],
            filters=RecordFilters(),
        )

        assert result.unwrap_err() == [UnknownFilesetArgument(fileset=missing)]
        assert not runtime_config.get().cache_dir.exists()

    def test_propagates_fileset_failure_before_opening_storage(self, project: PathInput) -> None:
        (project / "changes.py").write_text("raise SystemExit(7)")
        result = mark_records(
            PENDING,
            report=None,
            if_current=False,
            selection=RecordSelection(files=FilesetName("changes"), policy=None),
            check_names=(),
            relation_filters=(),
            filters=RecordFilters(),
        )

        assert result.unwrap_err() == [FilesetCommandFailed(scope=("fileset `changes`",), returncode=7, stderr="")]
        assert not runtime_config.get().cache_dir.exists()

    def test_report_read_failure_leaves_the_entire_batch_unchanged(self, mocker: MockerFixture) -> None:
        completed, _ = queue(REVIEW, DOCUMENTATION)
        seed_completed_result(completed.id, "failed", "preserve")
        before = read_records()
        error = CheckDatabaseError(path=database_path(), reason="read failed")
        mocker.patch.object(storage, "record_reports", return_value=Err([error]))

        assert mark_records(
            CheckStatus("passed"), report=None, if_current=False, **ALL_CHECKS, filters=RecordFilters()
        ).unwrap_err() == [error]
        assert read_records() == before

    def test_propagates_write_failure_without_returning_a_count(self, mocker: MockerFixture) -> None:
        before = queue(REVIEW)
        error = CheckDatabaseError(path=database_path(), reason="write failed")
        mocker.patch.object(storage, "update_results", return_value=Err([error]))

        result = mark_records(
            CheckStatus("failed"), report=None, if_current=False, **ALL_CHECKS, filters=RecordFilters()
        )

        assert result.unwrap_err() == [error]
        assert read_records() == before


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestCompleteActionRequest:
    @pytest.fixture
    def options(self, workspace_scope: None) -> ProcessingOptions:
        return make_processing_options(project_config.get().config_path)

    @staticmethod
    def issue_review(record_id: int, report: str, options: ProcessingOptions) -> ActionRequestId:
        seed_completed_result(record_id, "failed", report)
        request = ActionRequest(
            record_id=RecordId(record_id),
            text=f"Assess {report}",
            transitions=(CheckStatus("passed"), PENDING, CheckStatus("failed")),
        )
        return issue_action_request(request, options).unwrap()

    @pytest.fixture(autouse=True)
    def action_requests(self, workspace_scope: None) -> Iterator[None]:
        active = workspace.get()
        check = CheckName("review")
        definition = CheckDefinition.model_validate(
            {
                "relation": active.checks[check].relation,
                "files": "changes",
                "statuses": {
                    "pending": "No result.",
                    "suspected": "Awaiting review.",
                    "failed": "Needs a decision.",
                    "passed": "OK.",
                },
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
        with workspace.scope(active.replace(checks={**active.checks, check: definition})):
            yield

    @pytest.mark.parametrize(
        ("report", "expected"), [(None, "Evidence."), (CheckReport(""), ""), (CheckReport(" New.\n"), " New.\n")]
    )
    def test_updates_only_the_identified_record_in_its_own_context_and_restores_the_original_context(
        self, options: ProcessingOptions, report: CheckReport | None, expected: str
    ) -> None:
        (other,) = queue(REVIEW)
        with storage.record_context.scope(CheckContext(" Test ")):
            _, target = queue(REVIEW)
            request_id = self.issue_review(target.id, "Evidence.", options)

        completed = complete_action_request(
            request_id, CheckStatus("passed"), report=report, config_path=options.config_path
        ).unwrap()

        assert completed.records_changed == 1
        assert completed.context == " Test "
        assert completed.options == options
        assert storage.find_action_request(request_id).unwrap() is None
        assert storage.record_context.get() == "test"
        stored = read_records()
        assert other in stored
        assert {row.id: (row.status, row.report) for row in stored} == {
            other.id: ("pending", None),
            target.id: ("passed", expected),
        }

    def test_requeues_after_existing_work_and_clears_the_report(self, options: ProcessingOptions) -> None:
        record, pending = queue(REVIEW, DOCUMENTATION)
        request_id = self.issue_review(record.id, "Withdraw.", options)

        completed = complete_action_request(request_id, PENDING, report=None, config_path=options.config_path).unwrap()

        assert completed.records_changed == 1
        queued = query_records(
            **ALL_CHECKS, filters=RecordFilters(), scope=RecordQueryScope.current, **FULL_OUTPUT
        ).unwrap()
        assert [(row.record_id, row.status, row.report) for row in queued] == [
            (pending.id, PENDING, None),
            (record.id, PENDING, None),
        ]

    def test_accepts_an_outstanding_pending_request_outside_the_frontier(self, options: ProcessingOptions) -> None:
        predecessor, record = queue(("documentation", "@/rules", "@/src/a.py"), DOCUMENTATION)
        request = ActionRequest(
            record_id=RecordId(record.id),
            text="Check @/src/a.py against @/README.md.",
            transitions=(CheckStatus("passed"), CheckStatus("failed")),
        )
        request_id = issue_action_request(request, options).unwrap()

        completed = complete_action_request(
            request_id, CheckStatus("failed"), report=CheckReport("Findings."), config_path=options.config_path
        ).unwrap()

        assert completed.records_changed == 1
        stored = {row.id: row for row in read_records()}
        assert stored[predecessor.id] == predecessor
        updated = stored[record.id]
        assert (updated.status, updated.report, updated.queued_at) == ("failed", "Findings.", None)

    def test_checks_mark_can_override_a_processor_and_invalidates_the_request(
        self, options: ProcessingOptions
    ) -> None:
        (record,) = queue(REVIEW)
        request_id = self.issue_review(record.id, "Retained.", options)
        filters = RecordFilters(record_ids=frozenset({RecordId(record.id)}))

        assert (
            mark_records(
                CheckStatus("suspected"), report=None, if_current=False, **ALL_CHECKS, filters=filters
            ).unwrap()
            == 1
        )
        before = read_records()
        assert [(row.id, row.status, row.report) for row in before] == [(record.id, "suspected", "Retained.")]

        result = complete_action_request(
            request_id, CheckStatus("passed"), report=None, config_path=options.config_path
        )

        assert result.unwrap_err() == [ActionRequestUnavailable(action_request_id=request_id)]
        assert read_records() == before

    def test_self_transition_consumes_the_request_without_changing_the_record_age(
        self, options: ProcessingOptions
    ) -> None:
        (record,) = queue(REVIEW)
        request_id = self.issue_review(record.id, "Retained.", options)
        before = read_records()

        completed = complete_action_request(
            request_id, CheckStatus("failed"), report=None, config_path=options.config_path
        ).unwrap()

        assert completed.records_changed == 0
        assert storage.find_action_request(request_id).unwrap() is None
        retry = complete_action_request(
            request_id, CheckStatus("passed"), report=None, config_path=options.config_path
        )
        assert retry.unwrap_err() == [ActionRequestUnavailable(action_request_id=request_id)]
        assert read_records() == before

    @pytest.mark.parametrize("status", ["suspected", "Passed", "unknown", " passed "])
    def test_rejects_status_outside_the_allowed_outputs_even_if_the_check_declares_it(
        self, options: ProcessingOptions, status: str
    ) -> None:
        (record,) = queue(REVIEW)
        request_id = self.issue_review(record.id, "Retain.", options)
        before = read_records()

        result = complete_action_request(
            request_id, CheckStatus(status), report=CheckReport("Replace."), config_path=options.config_path
        )

        assert result.unwrap_err() == [
            ActionRequestStatusNotAllowed(action_request_id=request_id, status=CheckStatus(status))
        ]
        assert storage.find_action_request(request_id).unwrap() is not None
        assert read_records() == before

    @pytest.mark.parametrize(
        "case", ["hidden", "automatic", "removed", "terminal", "instructions", "order", "configuration"]
    )
    def test_rejects_an_incompatible_configuration_without_changing_the_request(
        self, case: str, options: ProcessingOptions, project: PathInput
    ) -> None:
        (record,) = queue(REVIEW)
        request_id = self.issue_review(record.id, "Retained.", options)
        before = read_records()
        saved = storage.find_action_request(request_id).unwrap()
        active = workspace.get()
        checks = dict(active.checks)
        name = CheckName("review")
        config_path = options.config_path
        if case == "configuration":
            config_path = ProjectConfigPath(project / "other.toml")
        elif case == "hidden":
            del checks[name]
        else:
            data = checks[name].model_dump(mode="json")
            processor = data["processors"]["resolve"]
            if case == "automatic":
                data["processors"]["resolve"] = {"kind": "constant", "input": ["failed"], "output": ["passed"]}
            elif case == "terminal":
                del data["processors"]["resolve"]
            elif case == "removed":
                del data["processors"]["resolve"]
                data["processors"]["assess"]["output"] = ["passed"]
                del data["statuses"]["failed"]
            elif case == "instructions":
                processor["text"] = "Review {report}"
            elif case == "order":
                processor["output"].reverse()
            checks[name] = CheckDefinition.model_validate(data)

        with workspace.scope(active.replace(checks=checks)):
            result = complete_action_request(request_id, CheckStatus("passed"), report=None, config_path=config_path)

        assert result.unwrap_err() == [ActionRequestUnavailable(action_request_id=request_id)]
        assert storage.find_action_request(request_id).unwrap() == saved
        assert read_records() == before

    def test_an_eligible_record_alone_does_not_authorize_completion(self, options: ProcessingOptions) -> None:
        (record,) = queue(REVIEW)
        seed_completed_result(record.id, "failed", "Retained.")
        guessed = ActionRequestId.build(record.id)
        before = read_records()

        result = complete_action_request(guessed, CheckStatus("passed"), report=None, config_path=options.config_path)

        assert result.unwrap_err() == [ActionRequestUnavailable(action_request_id=guessed)]
        assert read_records() == before

    @pytest.mark.parametrize(
        "operation", ["find_action_request", "record_details", "record_reports", "update_results"]
    )
    def test_propagates_storage_failure_without_changing_the_request(
        self, options: ProcessingOptions, operation: str, mocker: MockerFixture
    ) -> None:
        (record,) = queue(REVIEW)
        request_id = self.issue_review(record.id, "Retained.", options)
        before = read_records()
        saved = storage.find_action_request(request_id).unwrap()
        failure = CheckDatabaseError(path=database_path(), reason="storage unavailable")
        patched = mocker.patch.object(storage, operation, return_value=Err([failure]))

        result = complete_action_request(
            request_id, CheckStatus("passed"), report=None, config_path=options.config_path
        )

        assert result.unwrap_err() == [failure]
        mocker.stop(patched)
        assert storage.find_action_request(request_id).unwrap() == saved
        assert read_records() == before


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestResolveMarkTargets:
    def test_selects_current_and_retained_ids_with_the_same_file_filter_without_writing(self) -> None:
        old, current, excluded = queue(REVIEW, DOCUMENTATION, COVERAGE)
        seed_completed_result(current.id, "failed", "details")
        deactivate_records(old.id, excluded.id)
        before = read_records()
        selection = RecordSelection(files=frozenset({ProjectPathId("@/README.md")}), policy=PairSelectionPolicy.target)
        filters = RecordFilters(record_ids=frozenset(RecordId(row.id) for row in before))

        targets = _resolve_mark_targets(
            CheckStatus("passed"),
            if_current=False,
            selection=selection,
            check_names=(),
            relation_filters=(),
            filters=filters,
        ).unwrap()

        assert len(targets) == 2
        assert {row.record_id: (row.status, row.report) for row in targets} == {
            current.id: ("failed", "details"),
            old.id: (PENDING, None),
        }
        assert read_records() == before

    def test_reports_ineligible_ids_and_disallowed_statuses_together(self) -> None:
        old, hidden = queue(REVIEW, HIDDEN)
        deactivate_records(old.id)
        before = read_records()
        filters = RecordFilters(record_ids=frozenset({RecordId(old.id), RecordId(hidden.id)}))
        invalid = CheckStatus("unknown")

        result = _resolve_mark_targets(
            invalid, if_current=False, selection=None, check_names=(), relation_filters=(), filters=filters
        )

        assert result.unwrap_err() == [
            RecordNotCurrent(record_id=RecordId(hidden.id)),
            StatusNotAllowed(check=CheckName("review"), status=invalid),
        ]
        assert read_records() == before


@pytest.mark.usefixtures("workspace_scope", "runtime_settings", "storage_scope")
class TestApplyDecisions:
    def test_saves_unaffected_results_and_reports_each_stale_id_once_in_batch_order(self, project: PathInput) -> None:
        first, valid, last, outside = queue(
            ("review", "@/a", "@/b"),
            ("review", "@/x", "@/y"),
            ("review", "@/a", "@/c"),
            ("review", "@/a", "@/d"),
        )
        batch = list(
            reversed(
                query_records(
                    **ALL_CHECKS, filters=RecordFilters(), scope=RecordQueryScope.current, **FULL_OUTPUT
                ).unwrap()[:3]
            )
        )
        (project / "a").touch()
        (project / "b").touch()
        decisions = {row.record_id: (CheckStatus("failed"), CheckReport("details")) for row in batch}

        result = apply_decisions(batch, decisions, verify_files=True)

        assert result.unwrap_err() == [
            StaleRecord(record_id=RecordId(last.id)),
            StaleRecord(record_id=RecordId(first.id)),
        ]
        after = {row.id: row for row in read_records()}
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
        batch = query_records(
            **ALL_CHECKS, filters=RecordFilters(), scope=RecordQueryScope.current, **FULL_OUTPUT
        ).unwrap()
        record_id = batch[0].record_id
        (project / "y").mkdir()

        result = apply_decisions(batch, {record_id: (CheckStatus("passed"), None)}, verify_files=True)

        assert result.unwrap_err() == [StaleRecord(record_id=record_id)]
        assert read_records() == before

    @pytest.mark.parametrize("operation", ["differing_current_records", "update_results"])
    def test_storage_failure_leaves_the_batch_unchanged(self, operation: str, mocker: MockerFixture) -> None:
        before = queue(("review", "@/x", "@/y"))
        batch = query_records(
            **ALL_CHECKS, filters=RecordFilters(), scope=RecordQueryScope.current, **FULL_OUTPUT
        ).unwrap()
        error = CheckDatabaseError(path=database_path(), reason="storage unavailable")
        mocker.patch.object(storage, operation, return_value=Err([error]))

        result = apply_decisions(batch, {batch[0].record_id: (CheckStatus("passed"), None)}, verify_files=True)

        assert result.unwrap_err() == [error]
        assert read_records() == before

    def test_without_file_verification_requeues_even_after_a_file_appears(self, project: PathInput) -> None:
        (row,) = queue(("review", "@/x", "@/y"))
        seed_completed_result(row.id, "review", "withdraw")
        batch = query_records(
            **ALL_CHECKS, filters=RecordFilters(), scope=RecordQueryScope.current, **FULL_OUTPUT
        ).unwrap()
        (project / "y").touch()

        apply_decisions(batch, {RecordId(row.id): (PENDING, None)}, verify_files=False).unwrap()

        (stored,) = read_records()
        assert (stored.status, stored.report) == ("pending", None)
        assert stored.queued_at is not None


class TestCalculateResultChanges:
    @pytest.mark.parametrize(
        ("status", "report", "expected"),
        [
            (CheckStatus("failed"), None, {2: None}),
            (CheckStatus("passed"), None, {1: "details", 2: None}),
            (CheckStatus("failed"), CheckReport(""), {1: "", 2: ""}),
            (PENDING, None, {1: None}),
        ],
    )
    def test_returns_only_changes_with_their_final_reports(
        self, status: CheckStatus, report: CheckReport | None, expected: dict[int, str | None]
    ) -> None:
        failed = RecordDetails(
            record_id=RecordId(1),
            check=CheckName("review"),
            source=ProjectPathId("@/src/a.py"),
            target=ProjectPathId("@/README.md"),
            source_state=FileState.present,
            target_state=FileState.present,
            status=CheckStatus("failed"),
            report=CheckReport("details"),
        )
        pending = failed.replace(
            record_id=RecordId(2), source=ProjectPathId("@/src/b.py"), status=PENDING, report=None
        )

        updates = ((record, (status, report)) for record in (failed, pending))
        assert _calculate_result_changes(updates) == {key: (status, text) for key, text in expected.items()}

    def test_no_targets(self) -> None:
        assert _calculate_result_changes([]) == {}
