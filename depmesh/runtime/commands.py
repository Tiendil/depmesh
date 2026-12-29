from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from datetime import timedelta

from llm_tool_cli.cli import errors as cli_errors
from llm_tool_cli.config.project import project_config
from llm_tool_cli.config.runtime import runtime_config
from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.output import output
from llm_tool_cli.paths import PathInput, ProjectPathId, ProjectRootPath, normalize_path, resolve_project_root
from llm_tool_cli.paths.errors import InvalidProjectPath
from llm_tool_cli.protocol.logic_cells.base import LogicCell

from depmesh.check_records import complete_action_request as complete_request
from depmesh.check_records import (
    delete_context,
    delete_records,
    delete_unconfigured_records,
    issue_action_request,
    list_contexts,
    mark_records,
    query_records,
    resolve_record_selection,
)
from depmesh.check_records import scan as scan_records
from depmesh.check_records import summarize_records
from depmesh.checks import record_context
from depmesh.checks.entities import (
    ActionRequestId,
    CheckName,
    CheckReport,
    CheckStatus,
    PairSelectionPolicy,
    ProcessingLimits,
    ProcessingOptions,
    RecordCutoff,
    RecordDirectory,
    RecordField,
    RecordFilters,
    RecordId,
    RecordLimit,
    RecordQueryScope,
    RecordSelection,
)
from depmesh.discovery.entities import DependencyMatches
from depmesh.discovery.errors import UnknownRelationFilter
from depmesh.discovery.query import collect_dependency_matches, resolve_dependency_matches
from depmesh.domain.entities import ArtifactId, RelationDirection, RelationId
from depmesh.filesets import fileset_cache
from depmesh.filesets.entities import FilesetName, ResolvedProperties
from depmesh.filesets.errors import UnknownFilesetArgument
from depmesh.processing import process
from depmesh.processing.errors import ActionRequestContinuationFailed
from depmesh.protocol.cells import (
    ActionRequestCell,
    CheckProcessCell,
    CheckRecordsCell,
    CheckScanCell,
    CheckSummaryCell,
    ContextCell,
    DependenciesCell,
    FilesetMembersCell,
    FilesetMembershipsCell,
    check_delete_cell,
    check_mark_cell,
    context_delete_cell,
    fileset_cell,
    relation_cells,
)
from depmesh.workspace import Workspace, workspace


@unwrap_to_error
def dependencies(
    artifacts: list[ArtifactId],
    relation_filters: Sequence[RelationId],
    *,
    cwd: PathInput,
) -> Result[None]:
    compiled_workspace, root = _artifact_query_context().unwrap()
    relation_ids = selected_relation_ids(compiled_workspace.directions_by_id, relation_filters).unwrap()
    identities = normalize_input_artifacts(artifacts, root, cwd=cwd, allow_trailing_separator=False).unwrap()

    matches: DependencyMatches = {}
    for identity in identities:
        collect_dependency_matches(
            compiled_workspace.relations, identity, relation_ids=relation_ids, matches=matches
        ).unwrap()

    result = resolve_dependency_matches(matches).unwrap()
    return output.get().emit(
        [DependenciesCell(result=result, directions=tuple(compiled_workspace.directions_by_id.values()))]
    )


@unwrap_to_error
def scan_checks(
    *,
    check_names: Sequence[CheckName],
    relation_filters: Sequence[RelationId],
) -> Result[None]:
    """Present the committed scan statistics in configured status order."""
    selection = resolve_record_selection(
        selection=RecordSelection(files=None, policy=None), check_names=check_names, relation_filters=relation_filters
    ).unwrap()
    result = scan_records(selection=selection).unwrap()
    summary = CheckScanCell(
        statuses_by_check=_ordered_status_counts(result.statuses_by_check),
        files_examined=result.files_examined,
        records_created=result.records_created,
        records_removed=result.records_removed,
    )
    return output.get().emit([summary])


@unwrap_to_error
def process_checks(
    *,
    scan: bool,
    limits: ProcessingLimits,
    selection: RecordSelection | None,
    check_names: Sequence[CheckName],
    relation_filters: Sequence[RelationId],
) -> Result[None]:
    selection = selection or RecordSelection(files=None, policy=None)
    resolved = resolve_record_selection(
        selection=selection,
        check_names=check_names,
        relation_filters=relation_filters,
    ).unwrap()
    if scan:
        scan_records(selection=resolved).unwrap()
    result = process(limits=limits, selection=resolved).unwrap()
    counts = summarize_records(selection=resolved, filters=RecordFilters()).unwrap()
    cells: list[LogicCell] = [
        CheckProcessCell(result=result),
        CheckSummaryCell(statuses_by_check=_ordered_status_counts(counts)),
    ]
    if result.action_request is not None:
        options = ProcessingOptions(
            config_path=project_config.get().config_path,
            check_names=tuple(dict.fromkeys(check_names)),
            relation_filters=tuple(dict.fromkeys(relation_filters)),
            selection=selection,
            scan=scan,
            limits=limits,
        )
        request_id = issue_action_request(result.action_request, options).unwrap()
        cells.append(
            ActionRequestCell(
                action_request_id=request_id,
                request=result.action_request,
                config_path=options.config_path,
                cache_dir=runtime_config.get().cache_dir,
            )
        )
    return output.get().emit(cells)


@unwrap_to_error
def complete_action_request(
    action_request_id: ActionRequestId, status: CheckStatus, *, report: CheckReport | None, no_continue: bool
) -> Result[None]:
    completion = complete_request(
        action_request_id, status, report=report, config_path=project_config.get().config_path
    ).unwrap()
    output.get().emit([check_mark_cell(completion.records_changed)]).unwrap()
    if no_continue:
        return Ok(None)

    options = completion.options
    with record_context.scope(completion.context):
        result = process_checks(
            scan=options.scan,
            limits=options.limits,
            selection=options.selection,
            check_names=options.check_names,
            relation_filters=options.relation_filters,
        )
    if result.is_err():
        return Err([*result.unwrap_err(), ActionRequestContinuationFailed(action_request_id=action_request_id)])
    return result


@unwrap_to_error
def summarize_checks(  # noqa: CFQ002 - Keep raw options separate until endpoint normalization builds RecordFilters.
    *,
    cwd: PathInput,
    selection: RecordSelection | None,
    check_names: Sequence[CheckName],
    relation_filters: Sequence[RelationId],
    sources: Sequence[ArtifactId],
    targets: Sequence[ArtifactId],
    statuses: Sequence[CheckStatus],
    record_ids: Sequence[RecordId],
    older_than: timedelta | None,
) -> Result[None]:
    """Present current record counts across scans, including an empty selection."""
    _, root = _artifact_query_context().unwrap()
    filters = normalize_record_filters(
        root=root,
        cwd=cwd,
        sources=sources,
        targets=targets,
        statuses=statuses,
        record_ids=record_ids,
        older_than=older_than,
    ).unwrap()
    resolved = resolve_record_selection(
        selection=selection, check_names=check_names, relation_filters=relation_filters
    ).unwrap()
    counts = summarize_records(selection=resolved, filters=filters).unwrap()
    return output.get().emit([CheckSummaryCell(statuses_by_check=_ordered_status_counts(counts))])


def _ordered_status_counts(
    counts_by_check: Mapping[CheckName, Mapping[CheckStatus, int]],
) -> dict[CheckName, dict[CheckStatus, int]]:
    """Keep check order and list removed statuses alphabetically after configured ones."""
    checks = workspace.get().checks
    statuses_by_check = {}
    for name, counts in counts_by_check.items():
        configured = checks[name].statuses
        order = (*configured, *sorted(counts.keys() - set(configured)))
        statuses_by_check[name] = {status: counts[status] for status in order if status in counts}
    return statuses_by_check


@unwrap_to_error
def query_checks(  # noqa: CFQ002 - Keep raw options separate until endpoint normalization builds RecordFilters.
    *,
    cwd: PathInput,
    selection: RecordSelection | None,
    check_names: Sequence[CheckName],
    relation_filters: Sequence[RelationId],
    sources: Sequence[ArtifactId],
    targets: Sequence[ArtifactId],
    statuses: Sequence[CheckStatus],
    record_ids: Sequence[RecordId],
    older_than: timedelta | None,
    scope: RecordQueryScope,
    fields: tuple[RecordField, ...] | None,
    order_by: tuple[RecordField, ...] | None,
    limit: RecordLimit | None,
) -> Result[None]:
    """Normalize endpoint filters and describe each stored record using the active configuration."""
    project, root = _artifact_query_context().unwrap()
    filters = normalize_record_filters(
        root=root,
        cwd=cwd,
        sources=sources,
        targets=targets,
        statuses=statuses,
        record_ids=record_ids,
        older_than=older_than,
    ).unwrap()
    records = query_records(
        selection=selection,
        check_names=check_names,
        relation_filters=relation_filters,
        filters=filters,
        scope=scope,
        fields=fields,
        order_by=order_by,
        limit=limit,
    ).unwrap()
    checks = project.check_record_contexts(record.check for record in records)
    return output.get().emit([CheckRecordsCell(records=tuple(records), checks=checks, fields=fields)])


@unwrap_to_error
def mark_checks(  # noqa: CFQ002 - Keep raw options separate until endpoint normalization builds RecordFilters.
    status: CheckStatus,
    *,
    cwd: PathInput,
    report: CheckReport | None,
    if_current: bool,
    selection: RecordSelection | None,
    check_names: Sequence[CheckName],
    relation_filters: Sequence[RelationId],
    sources: Sequence[ArtifactId],
    targets: Sequence[ArtifactId],
    statuses: Sequence[CheckStatus],
    record_ids: Sequence[RecordId],
    older_than: timedelta | None,
) -> Result[None]:
    """Report only the changes committed for this selection."""
    _, root = _artifact_query_context().unwrap()
    filters = normalize_record_filters(
        root=root,
        cwd=cwd,
        sources=sources,
        targets=targets,
        statuses=statuses,
        record_ids=record_ids,
        older_than=older_than,
    ).unwrap()
    changed = mark_records(
        status,
        report=report,
        if_current=if_current,
        selection=selection,
        check_names=check_names,
        relation_filters=relation_filters,
        filters=filters,
    ).unwrap()
    return output.get().emit([check_mark_cell(changed)])


@unwrap_to_error
def delete_checks(  # noqa: CFQ002 - Keep raw options separate until endpoint normalization builds RecordFilters.
    *,
    cwd: PathInput,
    selection: RecordSelection | None,
    check_names: Sequence[CheckName],
    relation_filters: Sequence[RelationId],
    sources: Sequence[ArtifactId],
    targets: Sequence[ArtifactId],
    statuses: Sequence[CheckStatus],
    record_ids: Sequence[RecordId],
    older_than: timedelta | None,
    obsolete: bool,
) -> Result[None]:
    """Apply the same filters as the query preview and report committed deletions."""
    _, root = _artifact_query_context().unwrap()
    filters = normalize_record_filters(
        root=root,
        cwd=cwd,
        sources=sources,
        targets=targets,
        statuses=statuses,
        record_ids=record_ids,
        older_than=older_than,
    ).unwrap()
    removed = delete_records(
        selection=selection,
        check_names=check_names,
        relation_filters=relation_filters,
        filters=filters,
        obsolete=obsolete,
    ).unwrap()
    return output.get().emit([check_delete_cell(removed)])


@unwrap_to_error
def delete_unconfigured_checks() -> Result[None]:
    """Report removals for check names absent from the active configuration."""
    removed = delete_unconfigured_records().unwrap()
    return output.get().emit([check_delete_cell(removed)])


@unwrap_to_error
def list_check_contexts() -> Result[None]:
    contexts = list_contexts().unwrap()
    return output.get().emit([ContextCell(context=name, records=count) for name, count in contexts])


@unwrap_to_error
def delete_check_context() -> Result[None]:
    removed = delete_context().unwrap()
    return output.get().emit([context_delete_cell(removed)])


@unwrap_to_error
def normalize_record_artifacts(
    artifacts: Sequence[ArtifactId], *, policy: PairSelectionPolicy | None, cwd: PathInput
) -> Result[RecordSelection]:
    """Resolve explicit file arguments relative to the invocation directory."""
    _, root = _artifact_query_context().unwrap()
    paths = normalize_input_artifacts(artifacts, root, cwd=cwd, allow_trailing_separator=False).unwrap()
    return Ok(RecordSelection(files=frozenset(paths), policy=policy))


@unwrap_to_error
def normalize_record_directory(
    directory: ArtifactId, *, policy: PairSelectionPolicy | None, cwd: PathInput
) -> Result[RecordSelection]:
    """Allow a trailing directory separator without requiring the directory to exist."""
    _, root = _artifact_query_context().unwrap()
    (path,) = normalize_input_artifacts([directory], root, cwd=cwd, allow_trailing_separator=True).unwrap()
    return Ok(RecordSelection(files=RecordDirectory(directory=path), policy=policy))


@unwrap_to_error
def normalize_record_filters(  # noqa: CFQ002 - Path resolution needs both root and cwd alongside the five filters.
    *,
    root: ProjectRootPath,
    cwd: PathInput,
    sources: Sequence[ArtifactId],
    targets: Sequence[ArtifactId],
    statuses: Sequence[CheckStatus],
    record_ids: Sequence[RecordId],
    older_than: timedelta | None,
) -> Result[RecordFilters]:
    """Match stored values identically for all commands that filter records."""
    updated_before = None
    if older_than is not None:
        age_us = older_than // timedelta(microseconds=1)
        updated_before = RecordCutoff(time.time_ns() // 1000 - age_us)
    return Ok(
        RecordFilters(
            sources=frozenset(
                normalize_input_artifacts(sources, root, cwd=cwd, allow_trailing_separator=False).unwrap()
            ),
            targets=frozenset(
                normalize_input_artifacts(targets, root, cwd=cwd, allow_trailing_separator=False).unwrap()
            ),
            statuses=frozenset(statuses),
            record_ids=frozenset(record_ids),
            updated_before=updated_before,
        )
    )


def relations() -> Result[None]:
    directions = tuple(workspace.get().directions_by_id.values())
    return output.get().emit(list(relation_cells(directions)))


def list_filesets() -> Result[None]:
    definitions = sorted(workspace.get().catalog.definitions.items())
    return output.get().emit([fileset_cell(name, definition.properties) for name, definition in definitions])


@unwrap_to_error
def list_fileset_members(name: FilesetName) -> Result[None]:
    """Enumerate only the requested fileset, with its own resolved properties."""
    if name not in workspace.get().catalog.fileset_names:
        return Err([UnknownFilesetArgument(fileset=name)])
    cache = fileset_cache.get()
    members = {}
    for partition in cache.discover_fileset(name).unwrap():
        for path in partition.files:
            state = cache.file_state(path).unwrap()
            assert state is not None  # Discovery includes only eligible paths.
            members[path] = (state, partition.properties)
    return output.get().emit([FilesetMembersCell(fileset=name, members=dict(sorted(members.items())))])


@unwrap_to_error
def inspect_fileset_memberships(artifacts: list[ArtifactId], *, cwd: PathInput) -> Result[None]:
    compiled_workspace, root = _artifact_query_context().unwrap()
    identities = normalize_input_artifacts(artifacts, root, cwd=cwd, allow_trailing_separator=False).unwrap()
    fileset_names = sorted(compiled_workspace.catalog.fileset_names)
    cache = fileset_cache.get()
    cells: list[LogicCell] = []
    for identity in identities:
        state = cache.file_state(identity).unwrap()
        if state is None:
            continue

        memberships: dict[FilesetName, ResolvedProperties] = {}
        with error_scope("fileset query", environment=True):
            for name in fileset_names:
                properties = cache.resolve_member_properties(name, identity).unwrap()
                if properties is not None:
                    memberships[name] = properties
        if memberships:
            cells.append(FilesetMembershipsCell(artifact=identity, state=state, memberships=memberships))

    return output.get().emit(cells)


@unwrap_to_error
def _artifact_query_context() -> Result[tuple[Workspace, ProjectRootPath]]:
    """Resolve the active project root before checking filters or artifact arguments."""
    compiled_workspace = workspace.get()
    root = resolve_project_root(project_config.get().project_dir).unwrap()
    return Ok((compiled_workspace, root))


@unwrap_to_error
def normalize_input_artifacts(
    artifacts: Sequence[ArtifactId],
    root: ProjectRootPath,
    *,
    cwd: PathInput | None,
    allow_trailing_separator: bool,
) -> Result[list[ProjectPathId]]:
    """Resolve command arguments to distinct, sorted project identities."""
    identities: set[ProjectPathId] = set()
    for artifact in artifacts:
        candidate = artifact
        if allow_trailing_separator and artifact.startswith("@/"):
            candidate = ArtifactId("@/" + artifact.removeprefix("@/").rstrip("/"))
        normalized = normalize_path(candidate, root, cwd=cwd)
        if normalized.is_err(InvalidProjectPath):
            (error,) = normalized.unwrap_err()
            assert isinstance(error, InvalidProjectPath)
            if candidate != artifact and error.path == candidate:
                error = InvalidProjectPath(path=artifact)
            return Err([cli_errors.InvalidArguments(reason=error.format_message())])
        identities.add(normalized.unwrap())
    return Ok(sorted(identities))


def selected_relation_ids(
    directions_by_id: Mapping[RelationId, RelationDirection],
    relation_filters: Sequence[RelationId] | None,
) -> Result[set[RelationId]]:
    """Select all directions when the command supplies no filters."""
    if not relation_filters:
        return Ok(set(directions_by_id))

    selected: set[RelationId] = set()
    for relation_filter in relation_filters:
        direction = directions_by_id.get(relation_filter)
        if direction is None:
            return Err([UnknownRelationFilter(relation=relation_filter)])
        selected.add(direction.id)
    return Ok(selected)
