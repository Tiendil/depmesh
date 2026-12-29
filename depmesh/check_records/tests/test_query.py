import hashlib
from pathlib import Path

import pytest
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectPathId
from llm_tool_cli.paths.errors import InvalidProjectPath
from pytest_mock import MockerFixture

from depmesh.check_records import query, resolve_record_selection
from depmesh.checks.entities import (
    CheckFileSelection,
    CheckName,
    DirectorySelection,
    PairSelectionPolicy,
    RecordIdentity,
    RecordSelection,
)
from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest, FilesetName
from depmesh.filesets import FilesetCache, GlobSelection, fileset_cache
from depmesh.filesets.errors import FileReadFailed
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "workspace_scope"]


@pytest.mark.usefixtures("workspace_scope")
class TestDiscoverPairsByCheck:
    @pytest.mark.parametrize("policy", list(PairSelectionPolicy))
    def test_scans_every_pair_in_the_chain_regardless_of_policy(self, policy: PairSelectionPolicy) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {"a": "@/a", "b": "@/b", "c": "@/c", "d": "@/d"},
                "relations": {"links": {"reverse_id": "linked_by", "rules": ["a => b", "b => c", "c => d"]}},
            }
        )
        validate_declarations(config).unwrap()
        selection = CheckFileSelection(paths=frozenset({ProjectPathId("@/b")}), policy=policy)

        with workspace.scope(construct_workspace(config)), fileset_cache.scope(FilesetCache()):
            (relation,) = workspace.get().relations
            pairs = query.discover_pairs_by_check(relation, selection, known_pairs=frozenset(), cache={}).unwrap()

        assert pairs == {
            RelationPair(source=ProjectPathId(source), target=ProjectPathId(target))
            for source, target in [("@/a", "@/b"), ("@/b", "@/c"), ("@/c", "@/d")]
        }

    @pytest.mark.parametrize(
        ("selection", "expected_sources"),
        [
            (CheckFileSelection(paths=None, policy=PairSelectionPolicy.either), {"@/src/a.py"}),
            (
                CheckFileSelection(paths=frozenset({ProjectPathId("@/src/b.py")}), policy=PairSelectionPolicy.target),
                {"@/src/a.py", "@/src/b.py"},
            ),
            (CheckFileSelection(paths=frozenset(), policy=PairSelectionPolicy.both), {"@/src/a.py"}),
            (
                DirectorySelection(directory=ProjectPathId("@/tests"), policy=PairSelectionPolicy.source),
                {"@/src/a.py"},
            ),
        ],
        ids=["unrestricted", "explicit-missing-path", "empty", "directory"],
    )
    def test_scans_the_relation_and_includes_explicit_missing_paths(
        self,
        project: PathInput,
        mocker: MockerFixture,
        collected_output: CollectingEmitter,
        selection: CheckFileSelection | DirectorySelection,
        expected_sources: set[str],
    ) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        _, docs = workspace.get().relations
        discover = mocker.spy(GlobSelection, "discover_matches")

        pairs = query.discover_pairs_by_check(docs, selection, known_pairs=frozenset(), cache={}).unwrap()

        assert pairs == {
            RelationPair(source=ProjectPathId(source), target=ProjectPathId("@/README.md"))
            for source in expected_sources
        }
        assert discover.call_count == 1
        assert collected_output.cells == []

    @pytest.mark.parametrize(
        "paths", [None, frozenset({ProjectPathId("@/README.md")})], ids=["without-extra-paths", "with-extra-paths"]
    )
    def test_preserves_discovery_failure_and_rule_scope(
        self, project: PathInput, paths: frozenset[ProjectPathId] | None
    ) -> None:
        (project / "src").symlink_to(project / "tests")
        _, docs = workspace.get().relations
        selection = CheckFileSelection(paths=paths, policy=PairSelectionPolicy.either)

        (error,) = query.discover_pairs_by_check(docs, selection, known_pairs=frozenset(), cache={}).unwrap_err()

        assert isinstance(error, InvalidProjectPath)
        assert error.scope == ("rule `code => readme` (`docs`)", "source", "rule selection", "fileset `code`")


@pytest.mark.usefixtures("workspace_scope")
class TestDiscoverPairsByChecks:
    @pytest.mark.parametrize("paths", [None, frozenset({ProjectPathId("@/unrelated")})])
    def test_rechecks_stored_pairs_with_two_missing_glob_paths_under_current_bindings(
        self, paths: frozenset[ProjectPathId] | None
    ) -> None:
        check = CheckName("coverage")
        source = ProjectPathId("@/src/new.py")
        matching = RelationPair(source, ProjectPathId("@/tests/new.py"))
        unmatched = RelationPair(source, ProjectPathId("@/tests/other.py"))
        selection = CheckFileSelection(paths=paths, policy=PairSelectionPolicy.either)

        result = query.discover_pairs_by_checks(
            {check: selection}, known_pairs={check: frozenset({matching, unmatched})}
        ).unwrap()

        assert matching in result[check]
        assert unmatched not in result[check]

    def test_empty_selection(self) -> None:
        assert query.discover_pairs_by_checks({}, known_pairs={}).unwrap() == {}

    def test_keeps_canonical_pairs_in_check_order_and_shares_discovery_across_policies(
        self, collected_output: CollectingEmitter, mocker: MockerFixture
    ) -> None:
        module = ProjectPathId("@/src/a.py")
        paths = frozenset({module})
        selections = {
            CheckName("review"): CheckFileSelection(paths=paths, policy=PairSelectionPolicy.source),
            CheckName("coverage"): CheckFileSelection(paths=paths, policy=PairSelectionPolicy.either),
            CheckName("documentation"): CheckFileSelection(paths=paths, policy=PairSelectionPolicy.target),
        }
        discover = mocker.spy(query, "discover_relation_pairs")

        pairs = query.discover_pairs_by_checks(selections, known_pairs={}).unwrap()

        assert list(pairs) == list(selections)
        assert pairs == {
            "review": {RelationPair(module, ProjectPathId("@/README.md"))},
            "coverage": {
                RelationPair(module, ProjectPathId("@/tests/a.py")),
                RelationPair(module, ProjectPathId("@/tests/shared.py")),
            },
            "documentation": {RelationPair(module, ProjectPathId("@/README.md"))},
        }
        assert discover.call_count == 2
        assert collected_output.cells == []

    def test_keeps_different_input_sets_separate_for_the_same_relation(self) -> None:
        first = ProjectPathId("@/src/first.py")
        second = ProjectPathId("@/src/second.py")
        readme = ProjectPathId("@/README.md")
        selections = {
            CheckName("documentation"): CheckFileSelection(
                paths=frozenset({first}), policy=PairSelectionPolicy.either
            ),
            CheckName("review"): CheckFileSelection(paths=frozenset({second}), policy=PairSelectionPolicy.either),
        }

        assert query.discover_pairs_by_checks(selections, known_pairs={}).unwrap() == {
            "documentation": {RelationPair(first, readme)},
            "review": {RelationPair(second, readme)},
        }

    def test_keeps_known_missing_pairs_local_to_each_check(self) -> None:
        selection = CheckFileSelection(paths=None, policy=PairSelectionPolicy.either)
        documentation, review = CheckName("documentation"), CheckName("review")
        pair = RelationPair(ProjectPathId("@/src/missing.py"), ProjectPathId("@/README.md"))

        pairs = query.discover_pairs_by_checks(
            {documentation: selection, review: selection}, known_pairs={documentation: frozenset({pair})}
        ).unwrap()

        assert pairs == {documentation: {pair}, review: set()}

    def test_shares_discovery_with_file_selection_for_one_invocation(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        selection = CheckFileSelection(paths=None, policy=PairSelectionPolicy.either)
        selections = {CheckName("documentation"): selection, CheckName("review"): selection}
        discover = mocker.spy(GlobSelection, "discover_matches")
        discover_pairs = mocker.spy(query, "discover_all_relation_pairs")
        review = CheckName("review")
        request = RecordSelection(files=FilesetName("code"), policy=PairSelectionPolicy.source)

        _, resolved = resolve_record_selection(selection=request, check_names=[review], relation_filters=()).unwrap()
        assert resolved == {review: CheckFileSelection(paths=frozenset(), policy=PairSelectionPolicy.source)}
        (project / "src").mkdir()
        (project / "src/a.py").touch()

        assert query.discover_pairs_by_checks(selections, known_pairs={}).unwrap() == {
            "documentation": set(),
            "review": set(),
        }
        assert discover.call_count == 1
        assert discover_pairs.call_count == 1

        with fileset_cache.scope(FilesetCache()):
            pairs = query.discover_pairs_by_checks(selections, known_pairs={}).unwrap()

        pair = RelationPair(ProjectPathId("@/src/a.py"), ProjectPathId("@/README.md"))
        assert pairs == {"documentation": {pair}, "review": {pair}}
        assert discover.call_count == 2
        assert discover_pairs.call_count == 2

    def test_stops_at_first_discovery_failure(self, project: PathInput, mocker: MockerFixture) -> None:
        (project / "src").symlink_to(project / "tests")
        unrestricted = CheckFileSelection(paths=None, policy=PairSelectionPolicy.either)
        selections = {
            CheckName("review"): CheckFileSelection(paths=frozenset(), policy=PairSelectionPolicy.either),
            CheckName("documentation"): unrestricted,
            CheckName("coverage"): unrestricted,
        }
        discover = mocker.spy(query, "discover_pairs_by_check")

        (error,) = query.discover_pairs_by_checks(selections, known_pairs={}).unwrap_err()

        assert isinstance(error, InvalidProjectPath)
        assert error.scope == ("rule `code => readme` (`docs`)", "source", "rule selection", "fileset `code`")
        assert discover.call_count == 1


@pytest.mark.usefixtures("workspace_scope")
class TestObserveCheckPairs:
    def test_rechecks_a_discovered_path_before_reading_its_digest(self, project: PathInput) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        check = CheckName("documentation")
        selection = CheckFileSelection(paths=None, policy=PairSelectionPolicy.either)
        pairs = query.discover_pairs_by_checks({check: selection}, known_pairs={}).unwrap()
        readme = project / "README.md"
        readme.unlink()
        readme.symlink_to(project / "src/a.py")

        assert query.observe_check_pairs(pairs, referenced_paths=frozenset()).unwrap_err() == [
            InvalidProjectPath(path=str(readme))
        ]

    def test_observes_referenced_paths_when_selection_matches_no_pairs(self, project: PathInput) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").write_bytes(b"changed")
        selected = ProjectPathId("@/src/a.py")
        pairs = {CheckName("review"): frozenset[RelationPair]()}

        result = query.observe_check_pairs(pairs, referenced_paths=frozenset({selected})).unwrap()

        assert result.digests == {selected: hashlib.sha256(b"changed").digest()}
        assert result.identities_by_check == {"review": set()}
        assert result.files_examined == 1

    def test_reads_shared_endpoints_once_and_sets_both_digests_in_canonical_order(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").write_bytes(b"test")
        source = ProjectPathId("@/src/a.py")
        target = ProjectPathId("@/README.md")
        pair = RelationPair(source, target)
        review, docs = CheckName("review"), CheckName("documentation")
        empty = CheckName("coverage")
        opened = mocker.spy(Path, "open")

        result = query.observe_check_pairs(
            {review: frozenset({pair}), empty: frozenset(), docs: frozenset({pair})}, referenced_paths=frozenset()
        ).unwrap()

        assert [call.args[0] for call in opened.call_args_list] == [project / "README.md", project / "src/a.py"]
        assert result.files_examined == 2
        assert list(result.identities_by_check) == [review, empty, docs]
        assert result.identities_by_check[empty] == set()
        for check in (review, docs):
            assert result.identities_by_check[check] == {
                RecordIdentity(
                    check=check,
                    source=source,
                    source_digest=FileDigest(hashlib.sha256(b"test").digest()),
                    target=target,
                    target_digest=FileDigest(hashlib.sha256(b"").digest()),
                )
            }

    def test_preserves_missing_endpoints(self) -> None:
        pair = RelationPair(ProjectPathId("@/src/new.py"), ProjectPathId("@/tests/shared.py"))
        check = CheckName("coverage")

        result = query.observe_check_pairs({check: frozenset({pair})}, referenced_paths=frozenset()).unwrap()

        assert result.files_examined == 2
        assert result.identities_by_check[check] == {
            RecordIdentity(check=check, source=pair.source, source_digest=None, target=pair.target, target_digest=None)
        }

    def test_rejects_the_first_endpoint_that_became_ineligible(self, project: PathInput) -> None:
        (project / "src").mkdir()
        pair = RelationPair(ProjectPathId("@/tests"), ProjectPathId("@/src"))

        (error,) = query.observe_check_pairs(
            {CheckName("coverage"): frozenset({pair})}, referenced_paths=frozenset()
        ).unwrap_err()

        assert isinstance(error, FileReadFailed)
        assert error.path == "@/src"

    def test_distinguishes_ineligible_references_from_missing_paths(self) -> None:
        directory, missing = ProjectPathId("@/tests"), ProjectPathId("@/missing")

        result = query.observe_check_pairs({}, referenced_paths=frozenset({directory, missing})).unwrap()

        assert result.digests == {missing: None}
        assert result.ineligible == {directory}
        assert result.files_examined == 2

    def test_no_participating_checks(self) -> None:
        result = query.observe_check_pairs({}, referenced_paths=frozenset()).unwrap()

        assert result.identities_by_check == {}
        assert result.files_examined == 0
