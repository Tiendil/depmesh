import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest
from depmesh.policies.entities import PolicyName, TaskIdentity
from depmesh.tasks.entities import ScanObservations


class TestScanObservations:
    @pytest.mark.parametrize("endpoint", ["source", "target"])
    def test_has_changed__compares_only_observed_versions_and_distinguishes_ineligible_paths(
        self, endpoint: str
    ) -> None:
        source, target = ProjectPathId("@/source"), ProjectPathId("@/target")
        selected = source if endpoint == "source" else target
        digest = FileDigest(b"x" * 32)
        missing = TaskIdentity(
            policy=PolicyName("review"), source=source, source_digest=None, target=target, target_digest=None
        )
        present = missing.replace(source_digest=digest, target_digest=digest)

        assert not ScanObservations(pairs_by_policy={}, digests={}, ineligible=frozenset()).has_changed(present)
        unchanged = ScanObservations(pairs_by_policy={}, digests={selected: digest}, ineligible=frozenset())
        assert not unchanged.has_changed(present)
        assert unchanged.has_changed(missing)
        deleted = ScanObservations(pairs_by_policy={}, digests={selected: None}, ineligible=frozenset())
        assert deleted.has_changed(present)
        assert not deleted.has_changed(missing)
        directory = ScanObservations(pairs_by_policy={}, digests={}, ineligible=frozenset({selected}))
        assert directory.has_changed(missing)
        assert directory.has_changed(present)

    def test_identities_by_policy__preserves_order_and_uses_only_paired_digests(self) -> None:
        pair = RelationPair(ProjectPathId("@/source"), ProjectPathId("@/target"))
        digest = FileDigest(b"x" * 32)
        review, audit = PolicyName("review"), PolicyName("audit")
        result = ScanObservations(
            pairs_by_policy={review: frozenset({pair}), audit: frozenset()},
            digests={pair.source: digest, pair.target: None, ProjectPathId("@/other"): None},
            ineligible=frozenset(),
        )

        identities = result.identities_by_policy
        assert list(identities) == [review, audit]
        assert identities == {
            review: {
                TaskIdentity(
                    policy=review, source=pair.source, source_digest=digest, target=pair.target, target_digest=None
                )
            },
            audit: set(),
        }

    def test_files_examined__includes_paths_that_did_not_yield_a_pair(self) -> None:
        result = ScanObservations(
            pairs_by_policy={},
            digests={ProjectPathId("@/changed"): None},
            ineligible=frozenset({ProjectPathId("@/dir")}),
        )

        assert result.files_examined == 2
