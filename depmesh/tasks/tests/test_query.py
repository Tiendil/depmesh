import hashlib
from pathlib import Path

import pytest
from llm_tool_cli.output.tests.helpers import CollectingEmitter
from llm_tool_cli.paths import PathInput, ProjectPathId
from llm_tool_cli.paths.errors import PathResolutionFailed
from pytest_mock import MockerFixture

from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import FileDigest
from depmesh.filesets import FilesetCache, GlobSelection, fileset_cache
from depmesh.filesets.errors import FileReadFailed, RequiredPropertyBinding
from depmesh.policies.entities import (
    EndpointMatch,
    FilesetExpression,
    PolicyFileSelection,
    PolicyName,
    TaskIdentity,
    TaskSelection,
)
from depmesh.tasks import query, resolve_task_selection
from depmesh.workspace import Config, construct_workspace, validate_declarations, workspace
from depmesh.workspace.tests.fixtures import project, workspace_scope

__all__ = ["project", "workspace_scope"]


@pytest.mark.usefixtures("workspace_scope")
class TestDiscoverPairsByPolicy:
    @pytest.mark.parametrize("match", list(EndpointMatch))
    def test_scans_every_pair_in_the_chain_regardless_of_match_mode(self, match: EndpointMatch) -> None:
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {"a": "@/a", "b": "@/b", "c": "@/c", "d": "@/d"},
                "relations": {"links": {"reverse_id": "linked_by", "rules": ["a => b", "b => c", "c => d"]}},
            }
        )
        validate_declarations(config).unwrap()
        selection = PolicyFileSelection(paths=frozenset({ProjectPathId("@/b")}), match=match)

        with workspace.scope(construct_workspace(config)), fileset_cache.scope(FilesetCache()):
            (relation,) = workspace.get().relations
            pairs = query.discover_pairs_by_policy(relation, selection, known_pairs=frozenset(), cache={}).unwrap()

        assert pairs == {
            RelationPair(source=ProjectPathId(source), target=ProjectPathId(target))
            for source, target in [("@/a", "@/b"), ("@/b", "@/c"), ("@/c", "@/d")]
        }


@pytest.mark.usefixtures("workspace_scope")
class TestDiscoverSelectionPairs:
    @pytest.mark.parametrize(
        "paths",
        [None, frozenset(), frozenset({ProjectPathId("@/src/a.py"), ProjectPathId("@/README.md")})],
        ids=["unrestricted", "empty", "enumerated"],
    )
    def test_reuses_full_discovery_when_all_selected_paths_are_enumerated(
        self,
        project: PathInput,
        mocker: MockerFixture,
        collected_output: CollectingEmitter,
        paths: frozenset[ProjectPathId] | None,
    ) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        _, docs = workspace.get().relations
        discover = mocker.spy(GlobSelection, "discover_matches")
        query_paths = mocker.spy(query, "discover_relation_pairs")

        pairs = query._discover_selection_pairs(docs, paths, cache={}).unwrap()

        assert pairs == {RelationPair(ProjectPathId("@/src/a.py"), ProjectPathId("@/README.md"))}
        assert discover.call_count == 1
        query_paths.assert_not_called()
        assert collected_output.cells == []

    def test_requeries_only_missing_and_skipped_paths_in_a_classified_selection(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        (project / "alias").symlink_to(".")
        config = Config.model_validate(
            {
                "version": 3,
                "filesets": {"docs": "@/**/*.md", "test": "@/tests/a.py"},
                "relations": {"links": {"reverse_id": "linked_by", "rules": ["docs => test"]}},
            }
        )
        validate_declarations(config).unwrap()
        present = ProjectPathId("@/README.md")
        alias = ProjectPathId("@/alias/README.md")
        missing = ProjectPathId("@/missing.md")
        paths = frozenset({present, alias, missing, ProjectPathId("@/tests")})
        query_paths = mocker.spy(query, "discover_relation_pairs")

        with workspace.scope(construct_workspace(config)), fileset_cache.scope(FilesetCache()):
            (relation,) = workspace.get().relations
            fileset_cache.get().ensure_file_states(paths).unwrap()
            pairs = query._discover_selection_pairs(relation, paths, cache={}).unwrap()

        assert pairs == {RelationPair(source, ProjectPathId("@/tests/a.py")) for source in (present, alias, missing)}
        query_paths.assert_called_once_with(relation, {alias, missing})

    def test_reports_an_earlier_missing_path_binding_failure_before_inspecting_a_later_path(
        self, project: PathInput
    ) -> None:
        (project / "z").symlink_to("z")
        tests, _ = workspace.get().relations
        paths = frozenset({ProjectPathId("@/tests/.py"), ProjectPathId("@/z")})

        result = query._discover_selection_pairs(tests, paths, cache={})

        assert result.is_err(RequiredPropertyBinding)

    def test_preserves_rule_scope_when_an_unclassified_path_cannot_be_inspected(self, project: PathInput) -> None:
        (project / "loop").symlink_to("loop")
        _, docs = workspace.get().relations

        (error,) = query._discover_selection_pairs(docs, frozenset({ProjectPathId("@/loop")}), cache={}).unwrap_err()

        assert isinstance(error, PathResolutionFailed)
        assert error.path == str(project / "loop")
        assert error.scope == ("rule `code => readme` (`docs`)", "source", "rule selection")

    def test_skips_supplied_paths_for_a_relation_without_rules(self, project: PathInput) -> None:
        (project / "loop").symlink_to("loop")
        _, docs = workspace.get().relations
        paths = frozenset({ProjectPathId("@/loop")})

        assert query._discover_selection_pairs(docs.replace(rules=()), paths, cache={}).unwrap() == set()


@pytest.mark.usefixtures("workspace_scope")
class TestDiscoverPairsByPolicies:
    @pytest.mark.parametrize("paths", [None, frozenset({ProjectPathId("@/unrelated")})])
    def test_rechecks_stored_pairs_with_two_missing_glob_paths_under_current_bindings(
        self, paths: frozenset[ProjectPathId] | None
    ) -> None:
        policy = PolicyName("coverage")
        source = ProjectPathId("@/src/new.py")
        matching = RelationPair(source, ProjectPathId("@/tests/new.py"))
        unmatched = RelationPair(source, ProjectPathId("@/tests/other.py"))
        selection = PolicyFileSelection(paths=paths, match=EndpointMatch.either)

        result = query.discover_pairs_by_policies(
            {policy: selection}, known_pairs={policy: frozenset({matching, unmatched})}
        ).unwrap()

        assert matching in result[policy]
        assert unmatched not in result[policy]

    def test_empty_selection(self) -> None:
        assert query.discover_pairs_by_policies({}, known_pairs={}).unwrap() == {}

    def test_keeps_canonical_pairs_in_policy_order_and_shares_discovery_across_match_modes(
        self, collected_output: CollectingEmitter, mocker: MockerFixture
    ) -> None:
        module = ProjectPathId("@/src/a.py")
        paths = frozenset({module})
        selections = {
            PolicyName("review"): PolicyFileSelection(paths=paths, match=EndpointMatch.source),
            PolicyName("coverage"): PolicyFileSelection(paths=paths, match=EndpointMatch.either),
            PolicyName("documentation"): PolicyFileSelection(paths=paths, match=EndpointMatch.target),
        }
        discover = mocker.spy(query, "discover_relation_pairs")

        pairs = query.discover_pairs_by_policies(selections, known_pairs={}).unwrap()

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
            PolicyName("documentation"): PolicyFileSelection(paths=frozenset({first}), match=EndpointMatch.either),
            PolicyName("review"): PolicyFileSelection(paths=frozenset({second}), match=EndpointMatch.either),
        }

        assert query.discover_pairs_by_policies(selections, known_pairs={}).unwrap() == {
            "documentation": {RelationPair(first, readme)},
            "review": {RelationPair(second, readme)},
        }

    def test_keeps_known_missing_pairs_local_to_each_policy(self) -> None:
        selection = PolicyFileSelection(paths=None, match=EndpointMatch.either)
        documentation, review = PolicyName("documentation"), PolicyName("review")
        pair = RelationPair(ProjectPathId("@/src/missing.py"), ProjectPathId("@/README.md"))

        pairs = query.discover_pairs_by_policies(
            {documentation: selection, review: selection}, known_pairs={documentation: frozenset({pair})}
        ).unwrap()

        assert pairs == {documentation: {pair}, review: set()}

    def test_shares_discovery_with_file_selection_for_one_invocation(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        selection = PolicyFileSelection(paths=None, match=EndpointMatch.either)
        selections = {PolicyName("documentation"): selection, PolicyName("review"): selection}
        discover = mocker.spy(GlobSelection, "discover_matches")
        discover_pairs = mocker.spy(query, "discover_all_relation_pairs")
        review = PolicyName("review")
        request = TaskSelection(files=FilesetExpression("code"), match=EndpointMatch.source)

        _, resolved = resolve_task_selection(selection=request, policy_names=[review]).unwrap()
        assert resolved == {review: PolicyFileSelection(paths=frozenset(), match=EndpointMatch.source)}
        (project / "src").mkdir()
        (project / "src/a.py").touch()

        assert query.discover_pairs_by_policies(selections, known_pairs={}).unwrap() == {
            "documentation": set(),
            "review": set(),
        }
        assert discover.call_count == 1
        assert discover_pairs.call_count == 1

        with fileset_cache.scope(FilesetCache()):
            pairs = query.discover_pairs_by_policies(selections, known_pairs={}).unwrap()

        pair = RelationPair(ProjectPathId("@/src/a.py"), ProjectPathId("@/README.md"))
        assert pairs == {"documentation": {pair}, "review": {pair}}
        assert discover.call_count == 2
        assert discover_pairs.call_count == 2

    def test_stops_at_first_discovery_failure_and_preserves_rule_scope(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        (project / "tests/.py").touch()
        unrestricted = PolicyFileSelection(paths=None, match=EndpointMatch.either)
        selections = {
            PolicyName("coverage"): PolicyFileSelection(paths=frozenset(), match=EndpointMatch.either),
            PolicyName("documentation"): unrestricted,
        }
        discover = mocker.spy(query, "discover_pairs_by_policy")

        (error,) = query.discover_pairs_by_policies(selections, known_pairs={}).unwrap_err()

        assert isinstance(error, RequiredPropertyBinding)
        assert error.scope == (
            "rule `code[module=$M] => named_tests[module=$M]` (`tests`)",
            "target",
            "rule selection",
            "property selection",
            "fileset `named_tests`",
            "file `@/tests/.py`",
            "property `module`",
        )
        assert discover.call_count == 1


@pytest.mark.usefixtures("workspace_scope")
class TestObservePolicyPairs:
    def test_rechecks_a_discovered_path_before_reading_its_digest(self, project: PathInput) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").touch()
        policy = PolicyName("documentation")
        selection = PolicyFileSelection(paths=None, match=EndpointMatch.either)
        pairs = query.discover_pairs_by_policies({policy: selection}, known_pairs={}).unwrap()
        readme = project / "README.md"
        readme.unlink()
        readme.symlink_to(readme)

        (error,) = query.observe_policy_pairs(pairs, referenced_paths=frozenset()).unwrap_err()

        assert isinstance(error, PathResolutionFailed)
        assert error.path == str(readme)

    def test_observes_referenced_paths_when_selection_matches_no_pairs(self, project: PathInput) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").write_bytes(b"changed")
        selected = ProjectPathId("@/src/a.py")
        pairs = {PolicyName("review"): frozenset[RelationPair]()}

        result = query.observe_policy_pairs(pairs, referenced_paths=frozenset({selected})).unwrap()

        assert result.digests == {selected: hashlib.sha256(b"changed").digest()}
        assert result.pairs_by_policy == {"review": set()}
        assert result.files_examined == 1

    def test_reuses_discovery_and_the_digests_read_once_for_shared_endpoints(
        self, project: PathInput, mocker: MockerFixture
    ) -> None:
        (project / "src").mkdir()
        (project / "src/a.py").write_bytes(b"test")
        source = ProjectPathId("@/src/a.py")
        target = ProjectPathId("@/README.md")
        pair = RelationPair(source, target)
        review, docs = PolicyName("review"), PolicyName("documentation")
        empty = PolicyName("coverage")
        pairs = {review: frozenset({pair}), empty: frozenset[RelationPair](), docs: frozenset({pair})}
        opened = mocker.spy(Path, "open")
        read = mocker.spy(query, "read_file_digests")

        result = query.observe_policy_pairs(pairs, referenced_paths=frozenset()).unwrap()

        assert [call.args[0] for call in opened.call_args_list] == [project / "README.md", project / "src/a.py"]
        assert result.files_examined == 2
        assert result.pairs_by_policy is pairs
        assert result.digests is read.spy_return.unwrap()
        assert list(result.pairs_by_policy) == [review, empty, docs]
        assert result.pairs_by_policy[empty] == set()
        for policy in (review, docs):
            assert result.identity_for(policy, pair) == TaskIdentity(
                policy=policy,
                source=source,
                source_digest=FileDigest(hashlib.sha256(b"test").digest()),
                target=target,
                target_digest=FileDigest(hashlib.sha256(b"").digest()),
            )

    def test_preserves_missing_endpoints(self) -> None:
        pair = RelationPair(ProjectPathId("@/src/new.py"), ProjectPathId("@/tests/shared.py"))
        policy = PolicyName("coverage")

        result = query.observe_policy_pairs({policy: frozenset({pair})}, referenced_paths=frozenset()).unwrap()

        assert result.files_examined == 2
        assert result.identity_for(policy, pair) == TaskIdentity(
            policy=policy, source=pair.source, source_digest=None, target=pair.target, target_digest=None
        )

    def test_rejects_the_first_endpoint_that_became_ineligible(self, project: PathInput) -> None:
        (project / "src").mkdir()
        pair = RelationPair(ProjectPathId("@/tests"), ProjectPathId("@/src"))

        (error,) = query.observe_policy_pairs(
            {PolicyName("coverage"): frozenset({pair})}, referenced_paths=frozenset()
        ).unwrap_err()

        assert isinstance(error, FileReadFailed)
        assert error.path == "@/src"

    def test_distinguishes_ineligible_references_from_missing_paths(self) -> None:
        directory, missing = ProjectPathId("@/tests"), ProjectPathId("@/missing")

        result = query.observe_policy_pairs({}, referenced_paths=frozenset({directory, missing})).unwrap()

        assert result.digests == {missing: None}
        assert result.ineligible == {directory}
        assert result.files_examined == 2

    def test_no_participating_policies(self) -> None:
        result = query.observe_policy_pairs({}, referenced_paths=frozenset()).unwrap()

        assert result.pairs_by_policy == {}
        assert result.files_examined == 0
