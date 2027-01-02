"""Fileset evaluation for one invocation and independent content digest reads."""

from __future__ import annotations

import hashlib
import stat
from collections.abc import Callable, Generator, Iterable, Set
from typing import TYPE_CHECKING, assert_never

from llm_tool_cli.config.project import project_config
from llm_tool_cli.core.context import ContextValue
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, UnwrapError, unwrap_to_error
from llm_tool_cli.paths import (
    ProjectGlobPattern,
    ProjectPathId,
    ResolvedProjectPath,
    contains_path,
    resolve_root_anchored_path,
)
from llm_tool_cli.paths.errors import PathResolutionFailed

from depmesh.domain.entities import FileDigest, FileState
from depmesh.filesets.bindings import Bindings, SelectionMatches
from depmesh.filesets.entities import FileDigests, FilesetName, FilesetPartition, ResolvedProperties, fileset_owner
from depmesh.filesets.errors import FileReadFailed
from depmesh.filesets.properties import group_members, resolve_property_map

if TYPE_CHECKING:
    from depmesh.filesets.selections import SelectionExpression


type Evaluation[T] = Generator[FilesetName, None, T]
type _GlobResult = tuple[ProjectGlobPattern, frozenset[ProjectPathId]]


@unwrap_to_error
def evaluate[T](steps: Evaluation[T], resolve: Callable[[FilesetName], Evaluation[T]]) -> Result[T]:
    """Run a selection, suspending it until each requested fileset has been cached.

    Only operands within one expression delegate with yield from. Each fileset
    has its own generator so reference depth does not consume the Python stack.
    """
    stack = [steps]
    try:
        while True:
            try:
                fileset = next(stack[-1])
            except StopIteration as finished:
                stack.pop()
                if not stack:
                    return Ok(finished.value)
            else:
                stack.append(resolve(fileset))
    finally:
        # A failed child leaves its parents suspended inside their error scopes.
        for pending in reversed(stack):
            pending.close()


class FilesetCache:
    """Bind one instance to fileset_cache for all evaluations in an active workspace."""

    __slots__ = (
        "_enumerations",
        "_classified",
        "_matches",
        "_partitions",
        "_present",
        "_missing",
        "_ineligible",
        "_glob_results",
        "_cycles",
    )

    def __init__(self) -> None:
        self._enumerations: dict[FilesetName, Result[SelectionMatches]] = {}
        self._classified: set[FilesetName] = set()
        self._matches: dict[tuple[FilesetName, ProjectPathId], Bindings | None] = {}
        self._partitions: dict[FilesetName, tuple[FilesetPartition, ...]] = {}
        self._present: set[ProjectPathId] = set()
        self._missing: set[ProjectPathId] = set()
        self._ineligible: set[ProjectPathId] = set()
        self._glob_results: list[_GlobResult] = []
        self._cycles: set[ProjectPathId] = set()

    def enumerate_fileset(self, fileset: FilesetName) -> Result[SelectionMatches]:
        """Return candidates, which may include unchecked paths until the first full discovery."""
        if fileset in self._enumerations:
            return self._enumerations[fileset]
        return evaluate(self.resolve_enumeration(fileset), self.resolve_enumeration)

    def resolve_enumeration(self, fileset: FilesetName) -> Evaluation[SelectionMatches]:
        """Suspend evaluation for uncached references, including deeply nested ones."""
        with error_scope(fileset_owner(fileset), environment=True):
            return (yield from self._enumerate_in_scope(fileset))

    def _enumerate_in_scope(self, fileset: FilesetName) -> Evaluation[SelectionMatches]:
        """Share candidates and failures with matching under the caller's fileset error scope."""
        if fileset not in self._enumerations:
            from depmesh.workspace import workspace

            definition = workspace.get().catalog.definitions[fileset]
            try:
                matches = yield from definition.selection.discovery_steps(definition.relevant_binding_names())
            except UnwrapError as error:
                self._enumerations[fileset] = Err(error.errors)
                raise
            self._enumerations[fileset] = Ok(matches)
        return self._enumerations[fileset].unwrap()

    @unwrap_to_error
    def discover_fileset_matches(self, fileset: FilesetName) -> Result[SelectionMatches]:
        """Classify all candidates before passing members to a consuming selection."""
        if fileset not in self._classified:
            matches = self.enumerate_fileset(fileset).unwrap()
            with error_scope(fileset_owner(fileset), environment=True):
                eligible = self.eligible_paths(matches.paths).unwrap()
            # Only eligible paths can match. Keep a single result for all later requests.
            if len(eligible) != len(matches.paths):
                self._enumerations[fileset] = Ok(matches.restrict_to(eligible))
            self._classified.add(fileset)
        return self._enumerations[fileset]

    @unwrap_to_error
    def discover_fileset(self, fileset: FilesetName) -> Result[tuple[FilesetPartition, ...]]:
        """Group eligible members by properties only when their properties are requested."""
        if fileset not in self._partitions:
            from depmesh.workspace import workspace

            matches = self.discover_fileset_matches(fileset).unwrap()
            definition = workspace.get().catalog.definitions[fileset]
            self._partitions[fileset] = group_members(fileset, definition.properties, matches).unwrap()
        return Ok(self._partitions[fileset])

    @unwrap_to_error
    def match_fileset(self, fileset: FilesetName, identity: ProjectPathId) -> Result[Bindings | None]:
        """Match one path without forcing discovery of the fileset."""
        key = (fileset, identity)
        if key in self._matches:
            return Ok(self._matches[key])
        if self.file_state(identity).unwrap() is None:
            return Ok(None)
        return evaluate(self.resolve_match(fileset, identity), lambda name: self.resolve_match(name, identity))

    def resolve_match(self, fileset: FilesetName, identity: ProjectPathId) -> Evaluation[Bindings | None]:
        """Cache completed matches and nonmatches of an eligible path."""
        key = (fileset, identity)
        if key not in self._matches:
            from depmesh.workspace import workspace

            definition = workspace.get().catalog.definitions[fileset]
            with error_scope(fileset_owner(fileset), environment=True):
                self._matches[key] = yield from definition.selection.match_fileset_steps(
                    identity, definition.relevant_binding_names(), lambda: self._enumerate_in_scope(fileset)
                )
        return self._matches[key]

    @error_scope("rule selection", environment=True)
    @unwrap_to_error
    def match_selection(self, selection: SelectionExpression, identity: ProjectPathId) -> Result[Bindings | None]:
        """Match a rule endpoint against one eligible path with all bindings relevant."""
        if self.file_state(identity).unwrap() is None:
            return Ok(None)
        return selection.match(identity, frozenset(selection.binding_availability()))

    @unwrap_to_error
    def resolve_member_properties(
        self, fileset: FilesetName, identity: ProjectPathId
    ) -> Result[ResolvedProperties | None]:
        """Resolve properties only for a matching path."""
        bindings = self.match_fileset(fileset, identity).unwrap()
        if bindings is None:
            return Ok(None)

        from depmesh.workspace import workspace

        with (
            error_scope(fileset_owner(fileset), environment=True),
            error_scope(f"file `{identity}`", environment=True),
        ):
            definition = workspace.get().catalog.definitions[fileset]
            return resolve_property_map(definition.properties, bindings)

    @unwrap_to_error
    def file_state(self, identity: ProjectPathId) -> Result[FileState | None]:
        """Observe a path once, leaving failures uncached."""
        if identity in self._present:
            return Ok(FileState.present)
        if identity in self._missing:
            return Ok(FileState.missing)
        if identity in self._ineligible:
            return Ok(None)
        state = file_state(identity).unwrap()
        match state:
            case FileState.present:
                self._present.add(identity)
            case FileState.missing:
                self._missing.add(identity)
            case None:
                self._ineligible.add(identity)
            case _:
                assert_never(state)
        return Ok(state)

    def register_glob(self, pattern: ProjectGlobPattern, paths: Iterable[ProjectPathId]) -> frozenset[ProjectPathId]:
        """Remember which paths this glob found, respecting earlier file observations."""
        present = frozenset(paths).difference(self._missing, self._ineligible)
        self._present.update(present)
        self._glob_results.append((pattern, present))
        return present

    def paths_for_direct_lookup(self, paths: Set[ProjectPathId]) -> frozenset[ProjectPathId]:
        """Find supplied paths that can add matches after full discovery, without inspecting files."""
        present = self._present.intersection(paths)
        # Missing and unchecked paths still need direct matching in diagnostic order.
        candidates = set(paths).difference(present, self._ineligible)
        # A file seen earlier may disappear before another glob runs, or lie under a skipped cycle.
        for pattern, discovered in self._glob_results:
            candidates.update(path for path in present - discovered if pattern.match(path) is not None)
        return frozenset(candidates)

    @unwrap_to_error
    def ensure_file_states(self, paths: Set[ProjectPathId]) -> Result[None]:
        """Inspect only unknown paths, in diagnostic order."""
        for path in sorted(paths - self._present - self._missing - self._ineligible):
            self.file_state(path).unwrap()
        return Ok(None)

    def register_cycle(self, directory: ProjectPathId) -> None:
        """Remember where recursive glob discovery stopped."""
        self._cycles.add(directory)

    def paths_to_recheck(self, paths: Set[ProjectPathId]) -> frozenset[ProjectPathId]:
        """Return supplied paths that can match a glob even when it cannot discover them."""
        candidates = self._missing.intersection(paths)
        if self._cycles:
            candidates.update(path for path in paths if any(contains_path(root, path) for root in self._cycles))
        return frozenset(candidates)

    @unwrap_to_error
    def eligible_paths(self, paths: Set[ProjectPathId]) -> Result[frozenset[ProjectPathId]]:
        """Keep present and missing files, excluding directories and other nonregular entries."""
        self.ensure_file_states(paths).unwrap()
        if self._ineligible.isdisjoint(paths):
            return Ok(frozenset(paths))
        return Ok(frozenset(paths - self._ineligible))


fileset_cache = ContextValue[FilesetCache]("fileset_cache")


@error_scope("rule selection", environment=True)
def discover_selection(selection: SelectionExpression) -> Result[SelectionMatches]:
    """Discover matches of a validated selection with all bindings relevant."""
    return selection.discover_matches(frozenset(selection.binding_availability()))


@unwrap_to_error
def file_state(identity: ProjectPathId) -> Result[FileState | None]:
    """Check a file in the active project, returning None for existing non-regular paths."""
    path = resolve_root_anchored_path(identity, project_config.get().project_dir).unwrap()
    return _resolved_file_state(path)


def _resolved_file_state(path: ResolvedProjectPath) -> Result[FileState | None]:
    """Follow links and classify the target without reading its contents."""
    try:
        mode = path.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return Ok(FileState.missing)
    except OSError as error:
        return Err([PathResolutionFailed(path=str(path), reason=str(error)).with_cause(error)])
    return Ok(FileState.present if stat.S_ISREG(mode) else None)


@unwrap_to_error
def read_file_digests(paths: Iterable[ProjectPathId]) -> Result[FileDigests]:
    """Map regular files to SHA-256 digest bytes and missing paths to None.

    Each link keeps its own path and uses its target's contents.
    Omit directories and other nonregular entries. Read errors fail the request.
    """
    digests: FileDigests = {}
    for identity in sorted(set(paths)):
        path = resolve_root_anchored_path(identity, project_config.get().project_dir).unwrap()
        state = _resolved_file_state(path).unwrap()
        match state:
            case None:
                continue
            case FileState.missing:
                digests[identity] = None
            case FileState.present:
                try:
                    with path.open("rb") as stream:
                        digests[identity] = FileDigest(hashlib.file_digest(stream, "sha256").digest())
                except OSError as error:
                    return Err([FileReadFailed(path=identity, reason=str(error)).with_cause(error)])
            case _:
                assert_never(state)
    return Ok(digests)
