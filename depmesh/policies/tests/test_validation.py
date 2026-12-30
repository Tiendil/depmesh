from __future__ import annotations

from depmesh.domain.entities import FilesetName, RelationId
from depmesh.policies import errors
from depmesh.policies.entities import PENDING, PolicyName, TaskStatus
from depmesh.policies.tests.make import STATUS_DEFINITIONS, make_policy
from depmesh.policies.validation import validate_policies


class TestValidatePolicies:
    def test_accepts_empty_declarations(self) -> None:
        assert validate_policies({}, set(), set(), set()).unwrap() is None

    def test_accepts_multiple_policies_for_one_direction(self) -> None:
        relation = RelationId("governed_by")
        policies = {
            PolicyName("incremental"): make_policy(relation=relation),
            PolicyName("strict"): make_policy(relation=relation),
        }

        assert validate_policies(policies, {relation}, set(), STATUS_DEFINITIONS.keys()).unwrap() is None

    def test_reports_only_unknown_relations_in_policy_declaration_order(self) -> None:
        policies = {
            PolicyName("z"): make_policy(relation=RelationId("missing")),
            PolicyName("valid"): make_policy(relation=RelationId("governs")),
            PolicyName("a"): make_policy(relation=RelationId("absent")),
        }

        assert validate_policies(policies, {RelationId("governs")}, set(), STATUS_DEFINITIONS.keys()).unwrap_err() == [
            errors.UnknownRelation(scope=("policy `z`",), relation=RelationId("missing")),
            errors.UnknownRelation(scope=("policy `a`",), relation=RelationId("absent")),
        ]

    def test_reports_undeclared_statuses_in_policy_order_with_exact_names(self) -> None:
        relation = RelationId("governs")
        policies = {PolicyName("audit"): make_policy(relation=relation)}
        statuses = {PENDING, TaskStatus("Passed"), TaskStatus("failed ")}

        assert validate_policies(policies, {relation}, set(), statuses).unwrap_err() == [
            errors.UnknownPolicyStatus(scope=("policy `audit`",), status=TaskStatus("passed")),
            errors.UnknownPolicyStatus(scope=("policy `audit`",), status=TaskStatus("failed")),
        ]

    def test_accepts_a_declared_fileset(self) -> None:
        relation = RelationId("governs")
        fileset = FilesetName("changes")
        policy = make_policy(relation=relation).replace(files=fileset)

        policies = {PolicyName("audit"): policy}
        assert validate_policies(policies, {relation}, {fileset}, STATUS_DEFINITIONS.keys()).unwrap() is None

    def test_accepts_prerequisite_cycles_between_distinct_policies(self) -> None:
        relation = RelationId("governs")
        first, second = PolicyName("review"), PolicyName("audit")
        policies = {
            first: make_policy(relation=relation).replace(prerequisites=(second,)),
            second: make_policy(relation=relation).replace(prerequisites=(first,)),
        }

        assert validate_policies(policies, {relation}, set(), STATUS_DEFINITIONS.keys()).unwrap() is None

    def test_rejects_self_reference(self) -> None:
        relation = RelationId("governs")
        name = PolicyName("review")
        policies = {name: make_policy(relation=relation).replace(prerequisites=(name,))}

        assert validate_policies(policies, {relation}, set(), STATUS_DEFINITIONS.keys()).unwrap_err() == [
            errors.SelfPrerequisite(scope=("policy `review`",)),
        ]

    def test_reports_all_unknown_references_in_declaration_order(self) -> None:
        relation = RelationId("governs")
        review = PolicyName("review")
        fileset = FilesetName("Changes")
        policies = {
            PolicyName("coverage"): make_policy(relation=RelationId("missing")).replace(
                prerequisites=(PolicyName("Review"), review, PolicyName("absent")),
                files=fileset,
            ),
            review: make_policy(relation=relation).replace(files=fileset),
        }

        result = validate_policies(policies, {relation}, {FilesetName("changes")}, STATUS_DEFINITIONS.keys())

        assert result.unwrap_err() == [
            errors.UnknownRelation(scope=("policy `coverage`",), relation=RelationId("missing")),
            errors.UnknownPrerequisite(scope=("policy `coverage`",), prerequisite=PolicyName("Review")),
            errors.UnknownPrerequisite(scope=("policy `coverage`",), prerequisite=PolicyName("absent")),
            errors.UnknownPolicyFileset(scope=("policy `coverage`",), fileset=fileset),
            errors.UnknownPolicyFileset(scope=("policy `review`",), fileset=fileset),
        ]
