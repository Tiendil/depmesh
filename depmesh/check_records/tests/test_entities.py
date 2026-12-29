import pytest
from llm_tool_cli.paths import ProjectPathId

from depmesh.check_records.entities import ScanObservations
from depmesh.checks.entities import CheckName, RecordIdentity
from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest


class TestScanObservations:
    @pytest.mark.parametrize("endpoint", ["source", "target"])
    def test_has_changed__compares_only_observed_versions_and_distinguishes_ineligible_paths(
        self, endpoint: str
    ) -> None:
        source, target = ProjectPathId("@/source"), ProjectPathId("@/target")
        selected = source if endpoint == "source" else target
        digest = FileDigest(b"x" * 32)
        missing = RecordIdentity(
            check=CheckName("review"), source=source, source_digest=None, target=target, target_digest=None
        )
        present = missing.replace(source_digest=digest, target_digest=digest)

        assert not ScanObservations(pairs_by_check={}, digests={}, ineligible=frozenset()).has_changed(present)
        unchanged = ScanObservations(pairs_by_check={}, digests={selected: digest}, ineligible=frozenset())
        assert not unchanged.has_changed(present)
        assert unchanged.has_changed(missing)
        deleted = ScanObservations(pairs_by_check={}, digests={selected: None}, ineligible=frozenset())
        assert deleted.has_changed(present)
        assert not deleted.has_changed(missing)
        directory = ScanObservations(pairs_by_check={}, digests={}, ineligible=frozenset({selected}))
        assert directory.has_changed(missing)
        assert directory.has_changed(present)

    def test_identities_by_check__preserves_order_and_uses_only_paired_digests(self) -> None:
        pair = RelationPair(ProjectPathId("@/source"), ProjectPathId("@/target"))
        digest = FileDigest(b"x" * 32)
        review, audit = CheckName("review"), CheckName("audit")
        result = ScanObservations(
            pairs_by_check={review: frozenset({pair}), audit: frozenset()},
            digests={pair.source: digest, pair.target: None, ProjectPathId("@/other"): None},
            ineligible=frozenset(),
        )

        identities = result.identities_by_check
        assert list(identities) == [review, audit]
        assert identities == {
            review: {
                RecordIdentity(
                    check=review, source=pair.source, source_digest=digest, target=pair.target, target_digest=None
                )
            },
            audit: set(),
        }

    def test_files_examined__includes_paths_that_did_not_yield_a_pair(self) -> None:
        result = ScanObservations(
            pairs_by_check={},
            digests={ProjectPathId("@/changed"): None},
            ineligible=frozenset({ProjectPathId("@/dir")}),
        )

        assert result.files_examined == 2
